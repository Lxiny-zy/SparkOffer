import { useState, useEffect, useRef } from "react";
import { useParams, useLocation, useNavigate } from "react-router-dom";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";
import {
  sendMessage,
  regenerateResumeReply,
  withdrawResumeTurn,
  endInterview,
  getReferenceAnswer,
  getInterviewSession,
  type RAGEvalMetrics,
} from "../api/interview";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { safeStorageGet, safeStorageRemove, safeStorageSet } from "@/lib/utils";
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

export default function Interview() {
  const { sessionId } = useParams<{ sessionId: string }>();
  const location = useLocation();
  const navigate = useNavigate();
  const resumeRequestRef = useRef<AbortController | null>(null);

  const initData: Record<string, any> = (location.state as Record<string, any>) || {};
  const [restoredMeta, setRestoredMeta] = useState<Record<string, any> | null>(null);
  const effectiveInit: Record<string, any> = initData.mode ? initData : restoredMeta || {};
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
  const [progress, setProgress] = useState(initData.progress || "");

  const [questions, setQuestions] = useState<Question[]>(initData.questions || []);
  const [currentIndex, setCurrentIndex] = useState(0);
  const [answers, setAnswers] = useState<Record<string | number, string>>({});
  const [drillInput, setDrillInput] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [evalProgress, setEvalProgress] = useState("");
  const [evalError, setEvalError] = useState<string | null>(null);
  const [hints, setHints] = useState<Record<string | number, HintState>>({});
  const [hintLoading, setHintLoading] = useState(false);
  const [showEndConfirm, setShowEndConfirm] = useState(false);

  const hasLocalResumeContent = initData.mode === "resume" && !!initData.message;
  const [restoring, setRestoring] = useState<boolean>(
    (!initData.mode || initData.mode === "resume") && !hasLocalResumeContent
  );
  const [backgroundSyncing, setBackgroundSyncing] = useState(false);
  const [restoreError, setRestoreError] = useState<string | null>(null);
  const [resumeRestoreWarning, setResumeRestoreWarning] = useState<string | null>(null);
  const [restoreAttempt, setRestoreAttempt] = useState(0);

  useLearningActivity(
    sessionId,
    "training",
    !restoring && !finished && !submitting && !reviewing && !sending && !hintLoading
  );

  const autoEvalDoneRef = useRef(false);
  const sendingRef = useRef(false);

  useEffect(
    () => () => {
      resumeRequestRef.current?.abort();
    },
    []
  );

  const draftKey = sessionId ? `drill:draft:${sessionId}` : null;
  const resumePendingKey = sessionId ? `resume:pending:${sessionId}` : null;
  const resumeDraftKey = sessionId ? `resume:draft:${sessionId}` : null;

  const { saveStatus, lastSavedAt, persistNow, disableAndClearDraft } = useBatchDraftSync({
    isBatchMode,
    sessionId,
    restoring,
    finished,
    draftKey,
    currentIndex,
    answers,
    hints,
  });

  const resumeDraftRestoredRef = useRef(false);
  useEffect(() => {
    if (isBatchMode || !resumeDraftKey || resumeDraftRestoredRef.current) return;
    resumeDraftRestoredRef.current = true;
    try {
      const raw = safeStorageGet(resumeDraftKey);
      if (raw) setInput(raw);
    } catch {
      /* storage unavailable */
    }
  }, [resumeDraftKey, isBatchMode]);

  useEffect(() => {
    if (isBatchMode || !resumeDraftKey || finished) return;
    const timer = window.setTimeout(() => {
      try {
        if (input) safeStorageSet(resumeDraftKey, input);
        else safeStorageRemove(resumeDraftKey);
      } catch {
        /* quota / private mode */
      }
    }, 300);
    return () => window.clearTimeout(timer);
  }, [input, isBatchMode, resumeDraftKey, finished]);

  useEffect(() => {
    if ((initData.mode && initData.mode !== "resume") || !sessionId) return;
    if (hasLocalResumeContent) setBackgroundSyncing(true);
    else setRestoring(true);
    setRestoreError(null);

    getInterviewSession(sessionId)
      .then((sess: any) => {
        setResumeRestoreWarning(null);
        setResumeSendError(null);
        setFailedResumeMessage("");
        const meta = sess.meta || {};
        const prog = meta.progress || {};
        setRestoredMeta({
          mode: sess.mode,
          topic: sess.topic,
          questions: sess.questions || [],
          company: meta.company,
          position: meta.position,
          meta,
        });
        if (sess.questions?.length) setQuestions(sess.questions);
        if (sess.mode === "resume") {
          const resumeState = sess.resume_state || {};
          if (resumeState.recoverable === false && !sess.review) {
            setRestoreError("该面试的进度数据已丢失，无法继续。请重新开始一场面试。");
            return;
          }
          if (sess.review || resumeState.is_finished || resumeState.phase === "end") {
            setFinished(true);
          }
        }
        if (prog.partial_answers) setAnswers({ ...prog.partial_answers });
        if (typeof prog.current_index === "number") setCurrentIndex(prog.current_index);
        if (prog.hints) setHints({ ...prog.hints });

        const restoredAnswers = prog.partial_answers || {};
        const qList = sess.questions || [];
        const idx = prog.current_index ?? 0;
        const qid = qList[idx]?.id;
        if (qid != null && restoredAnswers[String(qid)]) {
          setDrillInput(restoredAnswers[String(qid)]);
        }

        if (sess.mode === "resume" && Array.isArray(sess.transcript)) {
          if (sendingRef.current) return;
          const transcript: ChatMessage[] = sess.transcript.map((m: any) => ({
            role: m.role,
            content: m.content,
          }));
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

        const backendHasProgress = prog && (prog.partial_answers || prog.current_index != null);
        if (!backendHasProgress && draftKey) {
          try {
            const raw = safeStorageGet(draftKey);
            if (raw) {
              const local = JSON.parse(raw);
              if (local.partial_answers && Object.keys(local.partial_answers).length) {
                setAnswers({ ...local.partial_answers });
                const localIdx = typeof local.current_index === "number" ? local.current_index : 0;
                if (typeof local.current_index === "number") setCurrentIndex(local.current_index);
                const localQid = qList[localIdx]?.id;
                if (localQid != null && local.partial_answers[String(localQid)]) {
                  setDrillInput(local.partial_answers[String(localQid)]);
                }
                toast.info("已从本地缓存恢复未同步的草稿");
              }
            }
          } catch (e) {
            console.warn("localStorage fallback restore failed:", e);
          }
        }
      })
      .catch((err: unknown) => {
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
        setRestoring(false);
        setBackgroundSyncing(false);
      });
  }, [sessionId, initData.mode, initData.message, draftKey, resumePendingKey, restoreAttempt, hasLocalResumeContent]);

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

  const handleHint = async () => {
    if (!currentQ || hintLoading || !sessionId) return;
    const qid = currentQ.id;
    const current: HintState = hints[qid] || { stage: "none" };
    const nextMode = current.stage === "none" ? "hint" : "full";
    if (current.stage === "full") return;
    if (current[nextMode]) {
      setHints((p) => ({ ...p, [qid]: { ...p[qid], stage: nextMode } as HintState }));
      return;
    }
    setHintLoading(true);
    try {
      const topic = effectiveInit.topic || "";
      const data = await getReferenceAnswer(topic, currentQ.question, sessionId, qid, false, nextMode);
      setHints((p) => ({
        ...p,
        [qid]: { ...p[qid], [nextMode]: data.reference_answer, stage: nextMode } as HintState,
      }));
    } catch {
      toast.error(nextMode === "hint" ? "提示获取失败，请重试" : "参考答案获取失败，请重试");
    } finally {
      setHintLoading(false);
    }
  };

  const handleEndBatch = async () => {
    if (!sessionId) return;
    setShowEndConfirm(false);
    setSubmitting(true);
    setEvalProgress("");
    setEvalError(null);
    try {
      const answerList = questions.map((q) => ({
        question_id: q.id,
        answer: answers[q.id] || "",
      }));
      let ragMetrics: RAGEvalMetrics | null = null;
      const data = await endInterview(sessionId, answerList, {
        onProgress: (msg) => setEvalProgress(msg),
        onRAGMetrics: (m) => {
          ragMetrics = m;
        },
      });
      disableAndClearDraft();
      navigate(`/review/${sessionId}`, {
        state: {
          review: data.review,
          scores: data.scores,
          overall: data.overall,
          questions,
          answers: answerList,
          mode: effectiveInit.mode,
          topic: effectiveInit.topic,
          company: effectiveInit.company,
          position: effectiveInit.position,
          meta: data.meta || effectiveInit.meta,
          ragEvalMetrics: ragMetrics,
        },
      });
    } catch (err: unknown) {
      setEvalError(err instanceof Error ? err.message : "评估失败，请重试");
    } finally {
      setSubmitting(false);
    }
  };

  useEffect(() => {
    if (restoring || submitting || evalError || finished) return;
    if (questions.length === 0) return;
    if (!(location.state as Record<string, any> | null)?.autoEvaluate) return;
    if (autoEvalDoneRef.current) return;
    autoEvalDoneRef.current = true;
    void handleEndBatch();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [restoring, submitting, evalError, finished, questions.length]);

  const handleSend = async () => {
    const text = input.trim();
    if (!sessionId || !text || sending || resumeRestoreWarning) return;
    writeResumePendingTurn(resumePendingKey, text, messages.length);
    setMessages((prev) => [...prev, { role: "user", content: text }]);
    setInput("");
    if (resumeDraftKey) safeStorageRemove(resumeDraftKey);
    setSending(true);
    sendingRef.current = true;
    setSendProgress("");
    setResumeSendError(null);
    const controller = new AbortController();
    resumeRequestRef.current = controller;
    try {
      const data = await sendMessage(
        sessionId,
        text,
        { onProgress: (msg) => setSendProgress(msg) },
        controller.signal
      );
      setMessages((prev) => [...prev, { role: "assistant", content: data.message }]);
      clearResumePendingTurn(resumePendingKey);
      setResumeRestoreWarning(null);
      setFailedResumeMessage("");
      if (data.progress) setProgress(data.progress);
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
      resumeRequestRef.current ||
      reviewing ||
      resumeRestoreWarning ||
      !message ||
      (!isRecovery && (lastAssistant?.role !== "assistant" || lastUser?.role !== "user"))
    ) {
      return;
    }
    setSending(true);
    sendingRef.current = true;
    setSendProgress(isRecovery ? "正在恢复上一轮回复..." : "正在重新生成上一轮回复...");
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
    if (!sessionId || sending || resumeSendError || resumeRestoreWarning) return;
    setShowEndConfirm(false);
    setReviewing(true);
    setEvalProgress("");
    setResumeEvalError(null);
    try {
      const data = await endInterview(sessionId, null, {
        onProgress: (msg) => setEvalProgress(msg),
      });
      navigate(`/review/${sessionId}`, {
        state: {
          review: data.review,
          messages,
          mode: "resume",
          dimension_scores: data.dimension_scores,
          avg_score: data.avg_score,
        },
      });
    } catch (err: unknown) {
      setResumeEvalError(err instanceof Error ? err.message : "复盘生成失败，请重试");
    } finally {
      setReviewing(false);
    }
  };

  const modeBadge = isJobPrep
    ? { text: "JD 备面", variant: "blue" }
    : effectiveInit.mode === "topic_drill"
      ? { text: "专项训练", variant: "success" }
      : { text: "简历面试", variant: "default" };

  if (restoring) {
    return (
      <div className="flex-1 flex items-center justify-center">
        <Loader2 className="w-6 h-6 animate-spin text-primary" />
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
          questions={questions}
          currentIndex={currentIndex}
          answers={answers}
          drillInput={drillInput}
          hints={hints}
          hintLoading={hintLoading}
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
          onHint={() => void handleHint()}
          onEndBatch={() => void handleEndBatch()}
          onRequestEndConfirm={() => setShowEndConfirm(true)}
        />
      ) : (
        <ResumeInterviewStage
          modeBadge={modeBadge}
          topic={effectiveInit.topic}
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
        <div className="fixed inset-0 z-50 flex items-center justify-center" style={{ background: "var(--sig-overlay)" }}>
          <Card className="w-full max-w-sm mx-4 animate-fade-in">
            <CardContent className="p-5 text-center space-y-4">
              <h3 className="text-lg font-semibold">
                {isBatchMode ? (isJobPrep ? "确定结束备面？" : "确定结束训练？") : "确定结束面试？"}
              </h3>
              <p className="text-sm text-dim">
                {isBatchMode
                  ? `已完成 ${Object.keys(answers).filter((k) => answers[k]).length}/${questions.length} 题，结束后将进入 AI 评估。`
                  : "结束后将生成面试复盘报告。"}
              </p>
              <div className="flex justify-center gap-3 pt-2">
                <Button variant="outline" onClick={() => setShowEndConfirm(false)}>
                  继续答题
                </Button>
                <Button
                  variant="destructive"
                  onClick={() => void (isBatchMode ? handleEndBatch() : handleEndResume())}
                  disabled={!isBatchMode && (sending || !!resumeSendError || !!resumeRestoreWarning)}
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
