import { useState, useEffect, useRef } from "react";
import { useParams, useLocation, useNavigate } from "react-router-dom";
import { toast } from "sonner";
import {
  sendMessage,
  regenerateResumeReply,
  withdrawResumeTurn,
  endInterview,
  getReferenceAnswer,
  getInterviewSession,
  saveDrillProgress,
  getTopics,
  extractTopicNameMap,
  resolveTopicDisplayName,
  type RAGEvalMetrics,
} from "../api/interview";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { safeStorageGet, safeStorageRemove, safeStorageSet } from "@/lib/utils";
import { useAuth } from "../contexts/AuthContext";
import { userDraftKey } from "../lib/userDrafts";
import type { Question, ChatMessage } from "../types/api";
import { useLearningActivity } from "../hooks/useLearningActivity";
import {
  clearResumePendingTurn,
  readResumePendingTurn,
  writeResumePendingTurn,
  type HintState,
} from "../features/interview/interviewStorage";
import { useBatchDraftSync } from "../features/interview/useBatchDraftSync";
import { BatchInterviewStage } from "../features/interview/BatchInterviewStage";
import { ResumeInterviewStage } from "../features/interview/ResumeInterviewStage";

function formatResumePhaseProgress(
  phase?: string | null,
  explicitProgress?: string | null,
  isFinished?: boolean,
): string {
  if (explicitProgress && explicitProgress.trim()) return explicitProgress.trim();
  const normalized = (phase || "").trim().toLowerCase();
  if (normalized === "end") return "5/5 面试结束";
  switch (normalized) {
    case "greeting":
      return "1/5 开场破冰";
    case "self_intro":
      return "2/5 自我介绍";
    case "technical":
    case "tech_probe":
      return "3/5 技术考察";
    case "project_deep_dive":
      return "4/5 项目深挖";
    case "reverse_qa":
    case "candidate_qa":
      return "5/5 候选人反问";
    default:
      return isFinished ? "5/5 面试结束" : "";
  }
}

function isFailedReviewText(review: unknown): boolean {
  return (
    typeof review === "string" &&
    (review.includes("复盘报告生成失败") || review.includes("评估失败"))
  );
}

function inferTranscriptAnswers(
  questions: Question[],
  transcript: { role: string; content: string }[],
): Record<string, string> {
  const map: Record<string, string> = {};
  if (!questions?.length || !transcript?.length) return map;
  for (const q of questions) {
    const qText = (q.question || "").trim();
    let qIdx = transcript.findIndex((m) => m.role === "assistant" && (m.content || "").trim() === qText);
    if (qIdx < 0 && qText) {
      qIdx = transcript.findIndex((m) => {
        if (m.role !== "assistant") return false;
        const t = (m.content || "").trim();
        return !!t && (t.includes(qText) || qText.includes(t));
      });
    }
    const next = qIdx >= 0 ? transcript[qIdx + 1] : null;
    if (next?.role === "user" && next.content) {
      map[String(q.id)] = next.content;
    }
  }
  return map;
}

export default function Interview() {
  const { sessionId } = useParams<{ sessionId: string }>();
  // React Router reuses the route when just :sessionId changes. Never reuse
  // another session's answers, reconciliation flag, timers, or one-shot intent.
  return sessionId ? <InterviewSession key={sessionId} sessionId={sessionId} /> : null;
}

function InterviewSession({ sessionId }: { sessionId: string }) {
  const { user } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();
  const resumeRequestRef = useRef<AbortController | null>(null);

  const [initData] = useState<Record<string, any>>(() => location.state || {});
  const initialAutoEval = Boolean(initData.autoEvaluate);
  const initialForceReeval = Boolean(initData.forceReevaluate || initData.reevaluate);
  const allowReplaceEvalRef = useRef<boolean>(initialForceReeval);
  const [restoredMeta, setRestoredMeta] = useState<Record<string, any> | null>(null);
  const [topicNames, setTopicNames] = useState<Record<string, string>>({});
  const effectiveInit: Record<string, any> = restoredMeta ?? initData;
  const isBatchMode = effectiveInit.mode === "topic_drill" || effectiveInit.mode === "jd_prep";
  const isJobPrep = effectiveInit.mode === "jd_prep";

  const [messages, setMessages] = useState<ChatMessage[]>(() =>
    !isBatchMode && initData.message ? [{ role: "assistant", content: initData.message }] : []
  );
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [sendProgress, setSendProgress] = useState("");
  const [resumeSendError, setResumeSendError] = useState<string | null>(null);
  const [failedResumeMessage, setFailedResumeMessage] = useState("");
  const [resumeEvalError, setResumeEvalError] = useState<string | null>(null);
  const [withdrawing, setWithdrawing] = useState(false);
  const [finished, setFinished] = useState(false);
  const [reviewing, setReviewing] = useState(false);
  const [progress, setProgress] = useState(() => {
    const computed = formatResumePhaseProgress(
      initData.phase ?? initData.resume_state?.phase ?? initData.meta?.resume_phase,
      initData.progress,
    );
    if (computed) return computed;
    return initData.mode === "resume" && initData.message ? "1/5 开场破冰" : "";
  });

  const [questions, setQuestions] = useState<Question[]>(initData.questions || []);
  const [currentIndex, setCurrentIndex] = useState(0);
  const [answers, setAnswers] = useState<Record<string | number, string>>({});
  const [drillInput, setDrillInput] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [evalProgress, setEvalProgress] = useState("");
  const [evalError, setEvalError] = useState<string | null>(null);
  const [hints, setHints] = useState<Record<string | number, HintState>>({});
  const [hintLoadingMap, setHintLoadingMap] = useState<Record<string | number, boolean>>({});
  const [showEndConfirm, setShowEndConfirm] = useState(false);

  const hasLocalResumeContent = initData.mode === "resume" && !!initData.message;
  const [restoring, setRestoring] = useState<boolean>(
    !hasLocalResumeContent
  );
  const [backgroundSyncing, setBackgroundSyncing] = useState(false);
  const [restoreError, setRestoreError] = useState<string | null>(null);
  const [resumeRestoreWarning, setResumeRestoreWarning] = useState<string | null>(null);
  const [restoreAttempt, setRestoreAttempt] = useState(0);
  const [batchReconciled, setBatchReconciled] = useState(false);
  const mounted = useRef(false);
  const anyHintLoading = Object.values(hintLoadingMap).some(Boolean);

  useLearningActivity(
    sessionId,
    "training",
    !restoring && !restoreError && (!isBatchMode || batchReconciled) && !finished && !submitting && !reviewing && !sending && !anyHintLoading
  );

  const autoEvalDoneRef = useRef(false);
  const sendingRef = useRef(false);
  const endingRef = useRef(false);
  const endAbortRef = useRef<AbortController | null>(null);
  const hintInFlightRef = useRef<Set<string | number>>(new Set());
  const hintAbortMapRef = useRef<Map<string | number, AbortController>>(new Map());

  useEffect(() => {
    mounted.current = true;
    getTopics()
      .then((raw) => {
        if (mounted.current) setTopicNames(extractTopicNameMap(raw));
      })
      .catch(() => {});
    const hintControllers = hintAbortMapRef.current;
    return () => {
      mounted.current = false;
      resumeRequestRef.current?.abort();
      endAbortRef.current?.abort();
      hintControllers.forEach((ctrl) => ctrl.abort());
      hintControllers.clear();
    };
  }, []);

  useEffect(() => {
    if (!showEndConfirm) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !reviewing && !submitting) {
        setShowEndConfirm(false);
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [showEndConfirm, reviewing, submitting]);

  const draftKey = sessionId ? userDraftKey(user?.id, `drill:draft:${sessionId}`) : null;
  const resumePendingKey = sessionId ? userDraftKey(user?.id, `resume:pending:${sessionId}`) : null;
  const resumeDraftKey = sessionId ? userDraftKey(user?.id, `resume:draft:${sessionId}`) : null;

  const { saveStatus, lastSavedAt, persistNow, disableAndClearDraft, acceptRestored } = useBatchDraftSync({
    enabled: isBatchMode && batchReconciled && !submitting && !restoredMeta?.hasReview && !initialAutoEval,
    sessionId,
    draftKey,
    currentIndex,
    answers,
    hints,
  });

  const resumeDraftRestoredRef = useRef(false);
  const resumeInputRef = useRef(input);
  resumeInputRef.current = input;
  const resumeEndedRef = useRef(false);

  useEffect(() => {
    if (effectiveInit.mode !== "resume" || !resumeDraftKey || resumeDraftRestoredRef.current) return;
    resumeDraftRestoredRef.current = true;
    try {
      const raw = safeStorageGet(resumeDraftKey);
      if (raw) setInput(raw);
    } catch {
      /* storage unavailable */
    }
  }, [resumeDraftKey, effectiveInit.mode]);

  useEffect(() => {
    if (effectiveInit.mode === "resume" && finished) {
      resumeEndedRef.current = true;
      if (resumeDraftKey) safeStorageRemove(resumeDraftKey);
    }
  }, [effectiveInit.mode, finished, resumeDraftKey]);

  useEffect(() => {
    if (effectiveInit.mode !== "resume" || !resumeDraftKey || finished) return;
    const timer = window.setTimeout(() => {
      try {
        if (input) safeStorageSet(resumeDraftKey, input);
        else safeStorageRemove(resumeDraftKey);
      } catch {
        /* quota / private mode */
      }
    }, 300);
    return () => window.clearTimeout(timer);
  }, [input, effectiveInit.mode, resumeDraftKey, finished]);

  useEffect(() => {
    if (effectiveInit.mode !== "resume" || !resumeDraftKey) return;
    const flushResumeDraft = () => {
      try {
        if (resumeEndedRef.current) {
          safeStorageRemove(resumeDraftKey);
          return;
        }
        const latest = resumeInputRef.current;
        if (latest) safeStorageSet(resumeDraftKey, latest);
        else safeStorageRemove(resumeDraftKey);
      } catch {
        /* quota / private mode */
      }
    };
    const onVisibility = () => {
      if (document.visibilityState === "hidden") flushResumeDraft();
    };
    window.addEventListener("pagehide", flushResumeDraft);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.removeEventListener("pagehide", flushResumeDraft);
      document.removeEventListener("visibilitychange", onVisibility);
      flushResumeDraft();
    };
  }, [effectiveInit.mode, resumeDraftKey]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setBatchReconciled(false);
    if (hasLocalResumeContent) setBackgroundSyncing(true);
    else setRestoring(true);
    setRestoreError(null);

    getInterviewSession(sessionId, signal)
      .then(async (sess: any) => {
        if (signal.aborted) return;
        if (!sess?.mode || (sess.session_id && sess.session_id !== sessionId)) throw new Error("无法核对当前面试会话");
        setResumeRestoreWarning(null);
        setResumeSendError(null);
        setFailedResumeMessage("");
        const meta = sess.meta || {};
        const prog = meta.progress || {};
        const sessionIsBatch = sess.mode === "topic_drill" || sess.mode === "jd_prep";
        const hasBrokenScores =
          Array.isArray(sess.scores) &&
          sess.scores.some((s: any) => s && !s.skipped && s.assessment !== "未作答" && s.score == null);
        const hasHealthyReview =
          Boolean(sess.review && String(sess.review).trim()) &&
          !isFailedReviewText(sess.review) &&
          !hasBrokenScores;
        if (initialAutoEval && (!hasHealthyReview || initialForceReeval)) {
          allowReplaceEvalRef.current = true;
        }
        setRestoredMeta({
          mode: sess.mode,
          topic: sess.topic,
          topic_name: sess.topic_name,
          questions: sess.questions || [],
          company: meta.company,
          position: meta.position,
          hasReview: hasHealthyReview,
          meta,
        });
        if (sessionIsBatch) setQuestions(sess.questions || []);
        if (hasHealthyReview && !allowReplaceEvalRef.current) setFinished(true);
        if (sess.mode === "resume") {
          const resumeState = sess.resume_state || {};
          if (resumeState.recoverable === false && !sess.review) {
            setRestoreError("该面试的进度数据已丢失，无法继续。请重新开始一场面试。");
            return;
          }
          const restoredProgress = formatResumePhaseProgress(
            sess.phase ?? resumeState.phase ?? meta.resume_phase,
            sess.progress ?? resumeState.progress,
            Boolean(sess.review || resumeState.is_finished || resumeState.phase === "end"),
          );
          if (restoredProgress) {
            setProgress(restoredProgress);
          } else if (Array.isArray(sess.transcript) && sess.transcript.length > 0 && !sess.review) {
            setProgress((cur) => cur || "1/5 开场破冰");
          }
          if ((hasHealthyReview && !allowReplaceEvalRef.current) || resumeState.is_finished || resumeState.phase === "end") {
            setFinished(true);
          }
        }
        const transcriptFallbackAnswers =
          sessionIsBatch && Array.isArray(sess.transcript)
            ? inferTranscriptAnswers(sess.questions || [], sess.transcript)
            : {};
        const restoredAnswers: Record<string | number, string> = {
          ...transcriptFallbackAnswers,
          ...(prog.partial_answers || {}),
        };
        const qList = sess.questions || [];
        const maxQuestionIndex = Math.max(0, qList.length - 1);
        const clampQuestionIndex = (idx: number) =>
          Number.isFinite(idx) ? Math.min(Math.max(0, Math.trunc(idx)), maxQuestionIndex) : 0;

        let restoredIndex = typeof prog.current_index === "number" ? prog.current_index : 0;
        let restoredHints = { ...(prog.hints || {}) };
        let localDraft: any = null;
        if (sessionIsBatch && !sess.review && draftKey) {
          const raw = safeStorageGet(draftKey);
          try {
            if (raw) localDraft = JSON.parse(raw);
          } catch (e) {
            console.warn("localStorage draft restore failed:", e);
          }
          if (localDraft && typeof localDraft === "object") {
            // Preserve each non-empty offline answer; server progress may be
            // older because the last autosave was interrupted by a disconnect.
            for (const [questionId, answer] of Object.entries(localDraft.partial_answers || {})) {
              if (typeof answer === "string" && answer.trim()) restoredAnswers[questionId] = answer;
            }
            if (typeof localDraft.current_index === "number") {
              restoredIndex = Math.max(restoredIndex, localDraft.current_index);
            }
            restoredIndex = clampQuestionIndex(restoredIndex);
            restoredHints = { ...restoredHints, ...(localDraft.hints || {}) };
            try {
              await saveDrillProgress(sessionId, {
                current_index: restoredIndex,
                partial_answers: restoredAnswers,
                hints: restoredHints,
              });
              if (signal.aborted) return;
              if (safeStorageGet(draftKey) === raw) safeStorageRemove(draftKey);
            } catch {
              throw new Error("未能同步离线答案，本地草稿已保留。请重新加载后继续。");
            }
          }
        }
        restoredIndex = clampQuestionIndex(restoredIndex);
        setAnswers(restoredAnswers);
        setCurrentIndex(restoredIndex);
        setHints(restoredHints);
        if (sessionIsBatch && sess.questions?.length) {
          acceptRestored({ current_index: restoredIndex, partial_answers: restoredAnswers, hints: restoredHints });
          setBatchReconciled(true);
        }

        const idx = restoredIndex;
        const qid = qList[idx]?.id;
        setDrillInput(qid != null ? restoredAnswers[String(qid)] || "" : "");

        if (sess.mode === "resume" && Array.isArray(sess.transcript)) {
          if (sendingRef.current) return;
          const transcript: ChatMessage[] = sess.transcript.map((m: any) => ({
            role: m.role,
            content: m.content,
          }));
          if (sess.review) {
            clearResumePendingTurn(resumePendingKey);
            setMessages(transcript);
          } else {
            let pendingTurn = readResumePendingTurn(resumePendingKey);
            const last = transcript[transcript.length - 1];
            if (last?.role === "user") {
              const pendingMessage = String(last.content || "");
              pendingTurn = {
                version: 1,
                message: pendingMessage,
                transcriptLength: Math.max(0, transcript.length - 1),
                createdAt: Date.now(),
              };
              writeResumePendingTurn(resumePendingKey, pendingMessage, pendingTurn.transcriptLength);
              if (pendingTurn.message) {
                setFailedResumeMessage(pendingTurn.message);
                setResumeSendError("检测到上一轮回复尚未完成");
              }
            } else if (pendingTurn?.message) {
              const expectedIndex = pendingTurn.transcriptLength;
              const hasDurablePair =
                expectedIndex != null
                  ? transcript[expectedIndex]?.role === "user" &&
                    transcript[expectedIndex]?.content === pendingTurn.message &&
                    transcript[expectedIndex + 1]?.role === "assistant"
                  : transcript[transcript.length - 2]?.role === "user" &&
                    transcript[transcript.length - 2]?.content === pendingTurn.message &&
                    last?.role === "assistant";
              if (hasDurablePair) {
                clearResumePendingTurn(resumePendingKey);
              } else {
                transcript.push({ role: "user", content: pendingTurn.message });
                setFailedResumeMessage(pendingTurn.message);
                setResumeSendError("检测到上一轮回复尚未完成");
              }
            }
            setMessages(transcript);
          }
        }

      })
      .catch((err: unknown) => {
        if (signal.aborted) return;
        const message = err instanceof Error ? err.message : "无法加载会话";
        if (initData.mode === "resume" && initData.message) {
          setResumeRestoreWarning(`会话同步暂时失败：${message}`);
          const pendingTurn = readResumePendingTurn(resumePendingKey);
          if (pendingTurn?.message) {
            setMessages((prev) => {
              const last = prev[prev.length - 1];
              return last?.role === "user" && last.content === pendingTurn.message
                ? prev
                : [...prev, { role: "user", content: pendingTurn.message }];
            });
            setFailedResumeMessage(pendingTurn.message);
            setResumeSendError("检测到上一轮回复尚未完成");
          }
        } else {
          setRestoreError(message);
        }
      })
      .finally(() => {
        if (signal.aborted) return;
        setRestoring(false);
        setBackgroundSyncing(false);
      });
    return () => controller.abort();
  }, [sessionId, initData.mode, initData.message, initialAutoEval, initialForceReeval, draftKey, resumePendingKey, restoreAttempt, hasLocalResumeContent, acceptRestored]);

  const handleDrillInputChange = (value: string) => {
    setDrillInput(value);
    const q = questions[currentIndex];
    if (!q || finished) return;
    setAnswers((prev) => {
      const cur = prev[q.id];
      if (!value) {
        if (cur === undefined) return prev;
        const next = { ...prev };
        delete next[q.id];
        return next;
      }
      if (cur === value) return prev;
      return { ...prev, [q.id]: value };
    });
  };

  const currentQ = questions[currentIndex];
  const totalQ = questions.length;

  const handleDrillSubmit = () => {
    const text = drillInput.trim();
    if (!text || !currentQ) return;
    const nextAnswers = { ...answers, [currentQ.id]: text };
    setAnswers(nextAnswers);
    if (currentIndex < totalQ - 1) {
      const nextIdx = currentIndex + 1;
      setDrillInput(nextAnswers[questions[nextIdx]?.id] || "");
      setCurrentIndex(nextIdx);
      persistNow(nextIdx, nextAnswers, hints);
    } else {
      setDrillInput("");
      persistNow(currentIndex, nextAnswers, hints);
      setFinished(true);
    }
  };

  const handleSkip = () => {
    if (!currentQ) return;
    if (currentIndex < totalQ - 1) {
      const nextIdx = currentIndex + 1;
      setDrillInput(answers[questions[nextIdx]?.id] || "");
      setCurrentIndex(nextIdx);
      persistNow(nextIdx, answers, hints);
    } else {
      setDrillInput("");
      persistNow(currentIndex, answers, hints);
      setFinished(true);
    }
  };

  const handlePrev = () => {
    if (currentIndex <= 0) return;
    const prevIdx = currentIndex - 1;
    setDrillInput(answers[questions[prevIdx]?.id] || "");
    setCurrentIndex(prevIdx);
    persistNow(prevIdx, answers, hints);
  };

  const handleSelectQuestion = (idx: number) => {
    if (idx < 0 || idx >= totalQ || idx === currentIndex) return;
    setDrillInput(answers[questions[idx]?.id] || "");
    setCurrentIndex(idx);
    persistNow(idx, answers, hints);
  };

  const handleReturnToEdit = (targetIndex?: number) => {
    if (restoredMeta?.hasReview && !allowReplaceEvalRef.current) return;
    const rawIdx = typeof targetIndex === "number" ? targetIndex : currentIndex;
    const clampedIdx = Math.min(Math.max(0, rawIdx), Math.max(0, totalQ - 1));
    const targetQ = questions[clampedIdx];
    setFinished(false);
    setCurrentIndex(clampedIdx);
    setDrillInput(targetQ ? answers[targetQ.id] || "" : "");
    if (clampedIdx !== currentIndex) {
      persistNow(clampedIdx, answers, hints);
    }
  };

  const handleHint = async () => {
    if (!currentQ || !sessionId) return;
    const qid = currentQ.id;
    if (hintInFlightRef.current.has(qid)) return;
    const current: HintState = hints[qid] || { stage: "none" };
    const nextMode = current.stage === "none" ? "hint" : "full";
    if (current.stage === "full") return;
    if (current[nextMode]) {
      setHints((p) => ({ ...p, [qid]: { ...p[qid], stage: nextMode } as HintState }));
      return;
    }
    hintInFlightRef.current.add(qid);
    setHintLoadingMap((p) => ({ ...p, [qid]: true }));
    hintAbortMapRef.current.get(qid)?.abort();
    const controller = new AbortController();
    hintAbortMapRef.current.set(qid, controller);
    try {
      const topic = effectiveInit.topic || "";
      const data = await getReferenceAnswer(
        topic,
        currentQ.question,
        sessionId,
        qid,
        false,
        nextMode,
        undefined,
        controller.signal,
      );
      if (!mounted.current || controller.signal.aborted) return;
      setHints((p) => ({
        ...p,
        [qid]: { ...p[qid], [nextMode]: data.reference_answer, stage: nextMode } as HintState,
      }));
    } catch (err: any) {
      if (mounted.current && !controller.signal.aborted && err?.name !== "AbortError") {
        const prefix = nextMode === "hint" ? "提示获取失败" : "参考答案获取失败";
        const detail = err instanceof Error && err.message ? err.message : "请重试";
        toast.error(`${prefix}: ${detail}`);
      }
    } finally {
      hintInFlightRef.current.delete(qid);
      if (hintAbortMapRef.current.get(qid) === controller) {
        hintAbortMapRef.current.delete(qid);
      }
      if (mounted.current) {
        setHintLoadingMap((p) => {
          const next = { ...p };
          delete next[qid];
          return next;
        });
      }
    }
  };

  const resolvedTopicName = resolveTopicDisplayName(
    effectiveInit.topic,
    effectiveInit.topic_name,
    topicNames,
  );

  const handleEndBatch = async () => {
    if (!batchReconciled || submitting || endingRef.current) return;
    if (restoredMeta?.hasReview && !allowReplaceEvalRef.current) {
      navigate(`/review/${sessionId}`, { replace: true });
      return;
    }
    endingRef.current = true;
    setShowEndConfirm(false);
    setSubmitting(true);
    setEvalProgress("");
    setEvalError(null);
    endAbortRef.current?.abort();
    const controller = new AbortController();
    endAbortRef.current = controller;
    try {
      const answerList = questions.map((q) => ({
        question_id: q.id,
        answer: answers[q.id] || "",
      }));
      let ragMetrics: RAGEvalMetrics | null = null;
      const data = await endInterview(sessionId, answerList, {
        onProgress: (msg) => {
          if (mounted.current && !controller.signal.aborted) setEvalProgress(msg);
        },
        onRAGMetrics: (m) => {
          ragMetrics = m;
        },
      }, controller.signal);
      if (!mounted.current || controller.signal.aborted) return;
      disableAndClearDraft();
      navigate(`/review/${sessionId}`, {
        replace: true,
        state: {
          review: data.review,
          scores: data.scores,
          overall: data.overall,
          questions,
          answers: answerList,
          mode: effectiveInit.mode,
          topic: effectiveInit.topic,
          topic_name: resolvedTopicName || effectiveInit.topic_name,
          company: effectiveInit.company,
          position: effectiveInit.position,
          meta: data.meta ? { ...effectiveInit.meta, ...data.meta } : effectiveInit.meta,
          ragEvalMetrics: ragMetrics,
        },
      });
    } catch (err: any) {
      if (controller.signal.aborted || err?.name === "AbortError" || !mounted.current) return;
      setEvalError(err instanceof Error ? err.message : "评估失败，请重试");
    } finally {
      if (endAbortRef.current === controller) endAbortRef.current = null;
      endingRef.current = false;
      if (mounted.current) setSubmitting(false);
    }
  };

  useEffect(() => {
    if (restoring || restoreError || submitting || reviewing || evalError || resumeEvalError) return;
    if (!(location.state as Record<string, any> | null)?.autoEvaluate) return;
    if (isBatchMode) {
      if (!batchReconciled || questions.length === 0) return;
      if (autoEvalDoneRef.current) return;
      autoEvalDoneRef.current = true;
      if (restoredMeta?.hasReview && !allowReplaceEvalRef.current) {
        navigate(`/review/${sessionId}`, { replace: true });
        return;
      }
      navigate(location.pathname, { replace: true, state: null });
      void handleEndBatch();
      return;
    }
    if (effectiveInit.mode === "resume") {
      if (sending || withdrawing || resumeSendError || resumeRestoreWarning) return;
      if (autoEvalDoneRef.current) return;
      autoEvalDoneRef.current = true;
      if (restoredMeta?.hasReview && !allowReplaceEvalRef.current) {
        navigate(`/review/${sessionId}`, { replace: true });
        return;
      }
      navigate(location.pathname, { replace: true, state: null });
      void handleEndResume();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    batchReconciled,
    restoring,
    restoreError,
    submitting,
    reviewing,
    evalError,
    resumeEvalError,
    isBatchMode,
    effectiveInit.mode,
    sending,
    withdrawing,
    resumeSendError,
    resumeRestoreWarning,
    restoredMeta,
    questions.length,
    navigate,
    location.pathname,
    location.state,
    sessionId,
  ]);

  const handleSend = async () => {
    const text = input.trim();
    if (
      !sessionId ||
      !text ||
      sending ||
      sendingRef.current ||
      reviewing ||
      endingRef.current ||
      withdrawing ||
      finished ||
      !!resumeSendError ||
      !!resumeRestoreWarning
    ) {
      return;
    }
    writeResumePendingTurn(resumePendingKey, text, messages.length);
    setMessages((prev) => [...prev, { role: "user", content: text }]);
    setInput("");
    if (resumeDraftKey) safeStorageRemove(resumeDraftKey);
    setSending(true);
    sendingRef.current = true;
    setSendProgress("");
    setResumeSendError(null);
    resumeRequestRef.current?.abort();
    const controller = new AbortController();
    resumeRequestRef.current = controller;
    try {
      const data = await sendMessage(
        sessionId,
        text,
        {
          onProgress: (msg) => {
            if (mounted.current && resumeRequestRef.current === controller) {
              setSendProgress(msg);
            }
          },
        },
        controller.signal
      );
      setMessages((prev) => [...prev, { role: "assistant", content: data.message }]);
      clearResumePendingTurn(resumePendingKey);
      setResumeRestoreWarning(null);
      setFailedResumeMessage("");
      const nextProgress = formatResumePhaseProgress(
        data.phase ?? data.resume_state?.phase,
        data.progress,
        Boolean(data.is_finished),
      );
      if (nextProgress) setProgress(nextProgress);
      if (data.is_finished) setFinished(true);
    } catch (err: any) {
      if (err?.name !== "AbortError") {
        setFailedResumeMessage(text);
        setResumeSendError(err?.message || "网络异常，上一轮回复未能显示");
      }
    } finally {
      if (resumeRequestRef.current === controller) resumeRequestRef.current = null;
      setSending(false);
      sendingRef.current = false;
      setSendProgress("");
    }
  };

  const handleRegenerateResume = async () => {
    const isRecovery = !!resumeSendError;
    const lastAssistant = messages[messages.length - 1];
    const lastUser = messages[messages.length - 2];
    const message = isRecovery ? failedResumeMessage : lastUser?.content || "";
    if (
      !sessionId ||
      sending ||
      sendingRef.current ||
      resumeRequestRef.current ||
      reviewing ||
      endingRef.current ||
      withdrawing ||
      finished ||
      resumeRestoreWarning ||
      !message ||
      (!isRecovery && (lastAssistant?.role !== "assistant" || lastUser?.role !== "user"))
    ) {
      return;
    }
    setSending(true);
    sendingRef.current = true;
    setSendProgress(isRecovery ? "正在恢复上一轮回复..." : "正在重新生成上一轮回复...");
    resumeRequestRef.current?.abort();
    const controller = new AbortController();
    resumeRequestRef.current = controller;
    try {
      const data = await regenerateResumeReply(
        sessionId,
        message,
        { onProgress: (msg) => setSendProgress(msg) },
        controller.signal,
        !isRecovery
      );
      setMessages((prev) => {
        const next = [...prev];
        const last = next[next.length - 1];
        if ((!isRecovery && last?.role === "assistant") || (last?.role === "assistant" && last.content.startsWith("[错误]"))) {
          next[next.length - 1] = { role: "assistant", content: data.message };
          return next;
        }
        return [...next, { role: "assistant", content: data.message }];
      });
      clearResumePendingTurn(resumePendingKey);
      setResumeRestoreWarning(null);
      setResumeSendError(null);
      setFailedResumeMessage("");
      const regenProgress = formatResumePhaseProgress(
        data.phase ?? data.resume_state?.phase,
        data.progress,
        Boolean(data.is_finished),
      );
      if (regenProgress) setProgress(regenProgress);
      setFinished(Boolean(data.is_finished));
      if (data.recovered) toast.info("已恢复服务端完成的面试回复");
    } catch (err: any) {
      if (err?.name !== "AbortError") {
        const errMsg =
          err?.message ||
          (isRecovery ? "上一轮回复恢复失败，请稍后重试" : "上一轮回复重新生成失败，请稍后重试");
        if (isRecovery) setResumeSendError(errMsg);
        else toast.error(errMsg);
      }
    } finally {
      if (resumeRequestRef.current === controller) resumeRequestRef.current = null;
      setSending(false);
      sendingRef.current = false;
      setSendProgress("");
    }
  };

  const handleEditFailedAnswer = async () => {
    if (!sessionId || !failedResumeMessage || sending || withdrawing) return;
    setWithdrawing(true);
    try {
      await withdrawResumeTurn(sessionId, failedResumeMessage);
      setMessages((prev) => {
        const last = prev[prev.length - 1];
        return last?.role === "user" && last.content === failedResumeMessage ? prev.slice(0, -1) : prev;
      });
      clearResumePendingTurn(resumePendingKey);
      setInput(failedResumeMessage);
      setResumeSendError(null);
      setFailedResumeMessage("");
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "撤回失败，请重试");
    } finally {
      setWithdrawing(false);
    }
  };

  const handleEndResume = async () => {
    if (
      !sessionId ||
      sending ||
      sendingRef.current ||
      reviewing ||
      endingRef.current ||
      withdrawing ||
      resumeSendError ||
      resumeRestoreWarning
    ) {
      return;
    }
    if (restoredMeta?.hasReview && !allowReplaceEvalRef.current) {
      navigate(`/review/${sessionId}`, { replace: true });
      return;
    }
    endingRef.current = true;
    setShowEndConfirm(false);
    setReviewing(true);
    setEvalProgress("");
    setResumeEvalError(null);
    endAbortRef.current?.abort();
    const controller = new AbortController();
    endAbortRef.current = controller;
    try {
      const data = await endInterview(sessionId, null, {
        onProgress: (msg) => {
          if (mounted.current && !controller.signal.aborted) setEvalProgress(msg);
        },
      }, controller.signal);
      if (!mounted.current || controller.signal.aborted) return;
      resumeEndedRef.current = true;
      if (resumeDraftKey) safeStorageRemove(resumeDraftKey);
      navigate(`/review/${sessionId}`, {
        replace: true,
        state: {
          review: data.review,
          messages,
          mode: "resume",
          topic: effectiveInit.topic,
          topic_name: resolvedTopicName || effectiveInit.topic_name,
          dimension_scores: data.dimension_scores,
          avg_score: data.avg_score,
        },
      });
    } catch (err: any) {
      if (controller.signal.aborted || err?.name === "AbortError" || !mounted.current) return;
      setResumeEvalError(err instanceof Error ? err.message : "复盘生成失败，请重试");
    } finally {
      if (endAbortRef.current === controller) endAbortRef.current = null;
      endingRef.current = false;
      if (mounted.current) setReviewing(false);
    }
  };

  const modeBadge = isJobPrep
    ? { text: "JD 备面", variant: "blue" }
    : effectiveInit.mode === "topic_drill"
      ? { text: "专项训练", variant: "success" }
      : { text: "简历面试", variant: "default" };

  if (restoring) {
    return (
      <div role="status" className="sig-page sig-workspace flex-1 flex flex-col h-full">
        <span className="sr-only">正在加载面试会话...</span>
        <div className="sig-workspace-header flex items-center justify-between px-3 py-2.5 md:px-6 md:py-3">
          <div className="flex items-center gap-3">
            <Skeleton className="h-5 w-16" />
            <Skeleton className="h-4 w-28" />
          </div>
          <Skeleton className="h-8 w-20" />
        </div>
        <div className="flex-1 overflow-y-auto px-3 py-4 md:px-6 md:py-8 flex flex-col items-center gap-5">
          <div className="w-full max-w-[720px] flex items-center gap-3">
            <Skeleton className="h-[6px] flex-1 rounded-none" />
            <Skeleton className="h-4 w-10" />
          </div>
          <div className="w-full max-w-[720px] flex gap-3 md:gap-5">
            <div className="hidden md:flex flex-col items-center gap-2 pt-1 shrink-0">
              <Skeleton className="h-3 w-7" />
              <Skeleton className="h-12 w-2" />
            </div>
            <Card className="flex-1 min-w-0">
              <CardContent className="p-5 md:p-8 space-y-5">
                <div className="flex gap-2">
                  <Skeleton className="h-5 w-16" />
                  <Skeleton className="h-5 w-24" />
                </div>
                <div className="space-y-3">
                  <Skeleton className="h-6 w-5/6" />
                  <Skeleton className="h-6 w-2/3" />
                </div>
              </CardContent>
            </Card>
          </div>
          <div className="w-full max-w-[720px] space-y-3">
            <Skeleton className="h-24 w-full" />
            <div className="flex justify-end">
              <Skeleton className="h-10 w-28" />
            </div>
          </div>
        </div>
      </div>
    );
  }

  if (restoreError) {
    return (
      <div className="flex-1 flex items-center justify-center px-4">
        <Card className="max-w-md w-full">
          <CardContent className="p-6 text-center space-y-3">
            <div className="text-base font-medium">面试会话加载失败</div>
            <p className="text-sm text-dim">{restoreError}</p>
            <div className="flex justify-center gap-3">
              <Button variant="outline" onClick={() => navigate("/")}>
                返回首页
              </Button>
              <Button variant="default" onClick={() => setRestoreAttempt((v) => v + 1)}>
                重新加载
              </Button>
            </div>
          </CardContent>
        </Card>
      </div>
    );
  }

  if (isBatchMode && questions.length === 0) {
    return (
      <div className="flex-1 flex items-center justify-center px-4">
        <Card className="max-w-md w-full">
          <CardContent className="p-6 text-center space-y-3">
            <div className="text-base font-medium">会话已失效</div>
            <p className="text-sm text-dim">没有题目数据，可能是会话已被清理。请重新开始一场面试。</p>
            <Button variant="default" onClick={() => navigate("/")}>
              返回首页
            </Button>
          </CardContent>
        </Card>
      </div>
    );
  }

  return (
    <>
      {isBatchMode ? (
        <BatchInterviewStage
          modeBadge={modeBadge}
          isJobPrep={isJobPrep}
          company={effectiveInit.company}
          position={effectiveInit.position}
          topic={effectiveInit.topic}
          topicName={resolvedTopicName}
          questions={questions}
          currentIndex={currentIndex}
          answers={answers}
          drillInput={drillInput}
          hints={hints}
          hintLoading={currentQ ? !!hintLoadingMap[currentQ.id] : false}
          submitting={submitting}
          finished={finished}
          restoring={restoring}
          evalProgress={evalProgress}
          evalError={evalError}
          quality={restoredMeta?.meta?.question_quality ?? effectiveInit.quality ?? effectiveInit.meta?.question_quality}
          saveStatus={saveStatus}
          lastSavedAt={lastSavedAt}
          onDrillInputChange={handleDrillInputChange}
          onSubmitAnswer={handleDrillSubmit}
          onSkip={handleSkip}
          onPrev={handlePrev}
          onSelectQuestion={handleSelectQuestion}
          onReturnToEdit={!restoredMeta?.hasReview || allowReplaceEvalRef.current ? handleReturnToEdit : undefined}
          onHint={() => void handleHint()}
          onEndBatch={() => void handleEndBatch()}
          onRequestEndConfirm={() => setShowEndConfirm(true)}
        />
      ) : (
        <ResumeInterviewStage
          modeBadge={modeBadge}
          topic={effectiveInit.topic}
          topicName={resolvedTopicName}
          progress={progress}
          backgroundSyncing={backgroundSyncing}
          messages={messages}
          input={input}
          sending={sending}
          sendProgress={sendProgress}
          reviewing={reviewing}
          evalProgress={evalProgress}
          finished={finished}
          withdrawing={withdrawing}
          resumeRestoreWarning={resumeRestoreWarning}
          resumeSendError={resumeSendError}
          resumeEvalError={resumeEvalError}
          onInputChange={setInput}
          onSend={() => void handleSend()}
          onRegenerate={() => void handleRegenerateResume()}
          onEditFailedAnswer={() => void handleEditFailedAnswer()}
          onRetrySync={() => setRestoreAttempt((v) => v + 1)}
          onEndResume={() => void handleEndResume()}
          onRequestEndConfirm={() => setShowEndConfirm(true)}
        />
      )}

      {showEndConfirm && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center"
          style={{ background: "var(--sig-overlay)" }}
          onClick={() => {
            if (!reviewing && !submitting) setShowEndConfirm(false);
          }}
        >
          <Card
            interactive={false}
            role="dialog"
            aria-modal="true"
            className="w-full max-w-sm mx-4 animate-fade-in"
            onClick={(e) => e.stopPropagation()}
          >
            <CardContent className="p-5 text-center space-y-4">
              <h3 className="text-lg font-semibold">
                {isBatchMode ? (isJobPrep ? "确定结束备面？" : "确定结束训练？") : "确定结束面试？"}
              </h3>
              <p className="text-sm text-dim">
                {isBatchMode
                  ? `已完成 ${questions.filter((q) => (answers[q.id] || "").trim().length > 0).length}/${questions.length} 题，结束后将进入 AI 评估。`
                  : "结束后将生成面试复盘报告。"}
              </p>
              <div className="flex justify-center gap-3 pt-2">
                <Button variant="outline" onClick={() => setShowEndConfirm(false)} disabled={reviewing || submitting}>
                  继续答题
                </Button>
                <Button
                  variant="destructive"
                  onClick={() => void (isBatchMode ? handleEndBatch() : handleEndResume())}
                  disabled={
                    reviewing ||
                    submitting ||
                    (!isBatchMode && (sending || withdrawing || !!resumeSendError || !!resumeRestoreWarning))
                  }
                >
                  确认结束
                </Button>
              </div>
            </CardContent>
          </Card>
        </div>
      )}
    </>
  );
}
