import { useState, useEffect, useRef } from "react";
import { useParams, useLocation, useNavigate } from "react-router-dom";
import * as Dialog from "@radix-ui/react-dialog";
import { AlertTriangle, BookOpen, BriefcaseBusiness, Sparkles, RefreshCw, RotateCcw, Check } from "lucide-react";
import { toast } from "sonner";
import PracticeComparison from "../components/PracticeComparison";
import { Markdown } from "../components/ChatBubble";
import {
  getReview,
  getSessionRAGMetrics,
  syncSession,
  getTopics,
  extractTopicNameMap,
  resolveTopicDisplayName,
  type RAGEvalMetrics,
} from "../api/interview";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import type { Question, Score, Overall } from "../types/api";
import { QuestionQualityNotice } from "../components/QuestionQualityNotice";
import { useLearningActivity } from "../hooks/useLearningActivity";
import LearningReflection from "../components/LearningReflection";
import { DimensionScores } from "../features/review/ReviewLayoutPrimitives";
import { RESUME_DIMENSION_LABELS } from "../features/review/reviewUtils";
import { DrillReviewSection } from "../features/review/DrillReviewSection";
import { JobPrepReviewSection } from "../features/review/JobPrepReviewSection";
import { SoloRecordingReviewSection } from "../features/review/SoloRecordingReviewSection";

function inferAnswers(
  questions: Question[],
  transcript: { role: string; content: string; question_id?: string | number | null }[]
): { question_id: number | string; answer: string; inferred?: boolean }[] {
  if (!questions?.length || !transcript?.length) return [];
  const answerByQuestionId = new Map<string, string>();
  const legacyPairs: { question: string; answer: string }[] = [];
  for (let i = 0; i < transcript.length; i += 1) {
    const question = transcript[i];
    if (question.role !== "assistant") continue;
    const next = transcript[i + 1];
    const answer = next?.role === "user" ? next.content : "";
    if (next?.role === "user") i += 1;
    if (question.question_id !== null && question.question_id !== undefined) {
      answerByQuestionId.set(String(question.question_id), answer);
    } else {
      legacyPairs.push({ question: (question.content || "").trim(), answer });
    }
  }

  return questions.map((question) => {
    const id = String(question.id);
    if (answerByQuestionId.has(id)) {
      return { question_id: question.id, answer: answerByQuestionId.get(id) || "" };
    }

    // Older transcripts predate question IDs. Exact, one-to-one text matches
    // are a labeled compatibility fallback; substring matches are ambiguous.
    const questionText = (question.question || "").trim();
    const matchingQuestions = questions.filter((item) => (item.question || "").trim() === questionText);
    const matchingLegacyPairs = legacyPairs.filter((item) => item.question === questionText);
    if (questionText && matchingQuestions.length === 1 && matchingLegacyPairs.length === 1) {
      return { question_id: question.id, answer: matchingLegacyPairs[0].answer, inferred: true };
    }
    return { question_id: question.id, answer: "" };
  });
}

export default function Review() {
  const { sessionId } = useParams();
  const location = useLocation();
  const navigate = useNavigate();

  const stateData: Record<string, any> = (location.state as Record<string, any>) || {};

  const [review, setReview] = useState<string | null>(stateData.review || null);
  const [scores, setScores] = useState<Score[] | null>(stateData.scores || null);
  const [overall, setOverall] = useState<Overall | null>(stateData.overall || null);
  const [questions, setQuestions] = useState<Question[]>(stateData.questions || []);
  const [answers, setAnswers] = useState<{ question_id: number | string; answer: string; inferred?: boolean }[]>(stateData.answers || []);
  const [messages, setMessages] = useState<{ role: string; content: string }[]>(stateData.messages || []);
  const [mode, setMode] = useState<string | null>(stateData.mode || null);
  const [topic, setTopic] = useState<string | null>(stateData.topic || null);
  const [topicName, setTopicName] = useState<string | null>(stateData.topic_name || null);
  const [topicNames, setTopicNames] = useState<Record<string, string>>({});
  const [topicsCovered, setTopicsCovered] = useState<any[]>(stateData.topics_covered || []);
  const [meta, setMeta] = useState<Record<string, any>>(stateData.meta || {});
  const [showTranscript, setShowTranscript] = useState(false);
  const [refAnswersCache, setRefAnswersCache] = useState<Record<string, string>>({});
  const [ragEvalMetrics, setRagEvalMetrics] = useState<RAGEvalMetrics | null>(stateData.ragEvalMetrics || null);
  const [loading, setLoading] = useState(!review && !scores);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [retryAttempt, setRetryAttempt] = useState(0);
  const [syncing, setSyncing] = useState(false);
  const [showSyncConfirm, setShowSyncConfirm] = useState(false);

  useLearningActivity(sessionId, "review", !loading && !loadError);

  useEffect(() => {
    let active = true;
    getTopics()
      .then((raw) => {
        if (active) setTopicNames(extractTopicNameMap(raw));
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  const fetchedRef = useRef<string | null>(null);
  const reviewRouteRef = useRef<{ sessionId: string | undefined; locationKey: string }>({
    sessionId,
    locationKey: location.key,
  });
  const reviewRequestGenerationRef = useRef(0);
  const ragRequestGenerationRef = useRef(0);

  useEffect(() => {
    const previous = reviewRouteRef.current;
    if (previous.sessionId === sessionId && previous.locationKey === location.key) return;

    reviewRouteRef.current = { sessionId, locationKey: location.key };
    reviewRequestGenerationRef.current += 1;
    ragRequestGenerationRef.current += 1;
    fetchedRef.current = null;

    const nextState: Record<string, any> = (location.state as Record<string, any>) || {};
    setReview(nextState.review || null);
    setScores(nextState.scores || null);
    setOverall(nextState.overall || null);
    setQuestions(nextState.questions || []);
    setAnswers(nextState.answers || []);
    setMessages(nextState.messages || []);
    setMode(nextState.mode || null);
    setTopic(nextState.topic || null);
    setTopicName(nextState.topic_name || null);
    setTopicsCovered(nextState.topics_covered || []);
    setMeta(nextState.meta || {});
    setShowTranscript(false);
    setRefAnswersCache({});
    setRagEvalMetrics(nextState.ragEvalMetrics || null);
    setLoading(!nextState.review && !nextState.scores);
    setLoadError(null);
    setSyncing(false);
    setShowSyncConfirm(false);
  }, [sessionId, location.key, location.state]);

  useEffect(() => {
    const locState = (location.state as Record<string, any>) || {};
    if (!sessionId || !locState.review || !locState.scores || locState.meta?.synced_at) return;
    const requestSessionId = sessionId;
    const requestLocationKey = location.key;
    let cancelled = false;
    const isCurrent = () =>
      !cancelled &&
      reviewRouteRef.current.sessionId === requestSessionId &&
      reviewRouteRef.current.locationKey === requestLocationKey;

    getReview(requestSessionId)
      .then((res: any) => {
        if (!isCurrent() || !res?.meta?.synced_at) return;
        setMeta((prev) => ({ ...prev, ...res.meta }));
      })
      .catch(() => {
        // Ignore transient or unmocked GET /review/:id errors during background sync check
      });

    return () => {
      cancelled = true;
    };
  }, [sessionId, location.key, location.state]);

  useEffect(() => {
    const locState = (location.state as Record<string, any>) || {};
    if (!sessionId || review || scores) return;
    if (locState.review || locState.scores) return;
    if (fetchedRef.current === sessionId) return;

    fetchedRef.current = sessionId;
    const requestSessionId = sessionId;
    const requestLocationKey = location.key;
    const generation = ++reviewRequestGenerationRef.current;
    const isCurrentRequest = () =>
      generation === reviewRequestGenerationRef.current &&
      reviewRouteRef.current.sessionId === requestSessionId &&
      reviewRouteRef.current.locationKey === requestLocationKey;

    setLoading(true);
    getReview(requestSessionId)
      .then((data: any) => {
        if (!isCurrentRequest()) return;
        setReview(data.review);
        if (data.scores) setScores(data.scores);
        if (data.questions) setQuestions(data.questions);
        if (data.transcript) setMessages(data.transcript);
        if (data.mode) setMode(data.mode);
        if (data.topic) setTopic(data.topic);
        if (data.topic_name) setTopicName(data.topic_name);
        if (data.overall && Object.keys(data.overall).length) {
          setOverall(data.overall);
        } else if (data.weak_points) {
          const wp = Array.isArray(data.weak_points) ? data.weak_points : [];
          if (wp.length) setOverall((prev) => ({ ...prev, new_weak_points: wp }));
        }
        if (data.topics_covered) setTopicsCovered(data.topics_covered);
        if (data.meta) setMeta(data.meta);
        if (data.reference_answers && Object.keys(data.reference_answers).length) {
          setRefAnswersCache(data.reference_answers);
        }
        if (data.mode === "topic_drill" || data.mode === "jd_prep") {
          setAnswers(inferAnswers(data.questions || [], data.transcript || []));
        }
      })
      .catch((err: unknown) => {
        if (!isCurrentRequest()) return;
        setLoadError(err instanceof Error ? err.message : "网络异常");
      })
      .finally(() => {
        if (isCurrentRequest()) setLoading(false);
      });
  }, [sessionId, location.key, location.state, review, scores, retryAttempt]);

  useEffect(() => {
    const locState = (location.state as Record<string, any>) || {};
    const resolvedMode = mode || locState.mode;
    if (ragEvalMetrics || !sessionId || locState.ragEvalMetrics) return;
    if (!resolvedMode || resolvedMode === "resume" || resolvedMode === "recording") return;
    const requestSessionId = sessionId;
    const requestLocationKey = location.key;
    const generation = ++ragRequestGenerationRef.current;
    const isCurrentRequest = () =>
      generation === ragRequestGenerationRef.current &&
      reviewRouteRef.current.sessionId === requestSessionId &&
      reviewRouteRef.current.locationKey === requestLocationKey;

    getSessionRAGMetrics(requestSessionId)
      .then((records) => {
        if (!isCurrentRequest()) return;
        const evalRec = records.find((r) => r.stage === "answer_eval");
        if (evalRec && (evalRec.faithfulness != null || evalRec.answer_relevance != null)) {
          setRagEvalMetrics({
            faithfulness: evalRec.faithfulness == null ? null : Math.round(evalRec.faithfulness * 100),
            answer_relevance: evalRec.answer_relevance == null ? null : Math.round(evalRec.answer_relevance * 100),
            answer_correctness: evalRec.answer_correctness == null ? null : Math.round(evalRec.answer_correctness * 100),
            per_question:
              (evalRec.detail as Record<string, any> | undefined)?.per_question?.map((pq: any) => ({
                question_id: pq.qid,
                faithfulness: pq.f,
                answer_relevance: pq.ar,
              })) || [],
          });
        }
      })
      .catch(() => {});
  }, [sessionId, location.key, location.state, ragEvalMetrics, mode]);

  if (loading) {
    return (
      <div className="flex-1 flex items-center justify-center py-15 text-dim">
        <div className="flex flex-col items-center gap-3">
          <div className="flex gap-2">
            <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot" />
            <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot [animation-delay:0.2s]" />
            <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot [animation-delay:0.4s]" />
          </div>
          <span className="text-sm">加载复盘报告中...</span>
        </div>
      </div>
    );
  }

  if (loadError) {
    return (
      <div className="flex-1 flex items-center justify-center px-4">
        <Card className="max-w-md w-full">
          <CardContent className="p-6 text-center space-y-3">
            <div className="text-base font-medium">复盘报告加载失败</div>
            <p className="text-sm text-dim">{loadError}</p>
            <div className="flex justify-center gap-3">
              <Button variant="outline" onClick={() => navigate("/history")}>
                返回历史
              </Button>
              <Button
                variant="default"
                className="gap-1.5"
                onClick={() => {
                  fetchedRef.current = null;
                  setLoadError(null);
                  setLoading(true);
                  setRetryAttempt((v) => v + 1);
                }}
              >
                <RefreshCw size={14} />
                重新加载
              </Button>
            </div>
          </CardContent>
        </Card>
      </div>
    );
  }

  const currentMode = mode || stateData.mode;
  const isRecording = currentMode === "recording";
  const isJobPrep = currentMode === "jd_prep";
  const isRecordingDual = isRecording && (stateData.recording_mode === "dual" || questions.length > 0);
  const showDrill = currentMode === "topic_drill" || isRecordingDual;
  const title = isRecording ? "录音复盘" : isJobPrep ? "JD 备面复盘" : showDrill ? "训练复盘" : "面试复盘";
  const displayTopicName = resolveTopicDisplayName(topic, topicName, topicNames);

  const failedReviewPlaceholder =
    typeof review === "string" &&
    (review.includes("复盘报告生成失败") || review.includes("评估失败"));
  const hasNullScoredAnswer = (() => {
    if (currentMode !== "topic_drill" && currentMode !== "jd_prep") return false;
    if (
      Array.isArray(scores) &&
      scores.some((s: any) => s && !s.skipped && s.assessment !== "未作答" && s.score == null)
    ) {
      return true;
    }
    const answeredIds = new Set(
      (answers || [])
        .filter((a) => (a.answer || "").trim().length > 0)
        .map((a) => String(a.question_id)),
    );
    if (answeredIds.size === 0 || !Array.isArray(scores)) return false;
    const scoreById = new Map((scores || []).map((s) => [String(s.question_id), s]));
    for (const qid of answeredIds) {
      const matched = scoreById.get(qid);
      if (!matched || matched.score == null) return true;
    }
    return false;
  })();
  const needsReevaluation =
    !isRecording &&
    Boolean(
      sessionId &&
        (failedReviewPlaceholder ||
          hasNullScoredAnswer ||
          (currentMode === "resume" && (!review || !review.trim()))),
    );

  const handleReevaluate = () => {
    if (!sessionId) return;
    navigate(`/interview/${sessionId}`, {
      state: {
        autoEvaluate: true,
        forceReevaluate: true,
        mode: currentMode,
        topic,
        topic_name: displayTopicName || topicName,
        company: meta?.company,
        position: meta?.position,
      },
    });
  };

  const canSync = currentMode === "topic_drill" || isJobPrep;
  const synced = !!meta?.synced_at;

  const handleSync = async () => {
    if (!sessionId || syncing) return;
    const requestSessionId = sessionId;
    const requestLocationKey = location.key;
    const isCurrentSession = () =>
      reviewRouteRef.current.sessionId === requestSessionId &&
      reviewRouteRef.current.locationKey === requestLocationKey;

    setShowSyncConfirm(false);
    setSyncing(true);
    try {
      const res = await syncSession(requestSessionId);
      if (!isCurrentSession()) return;
      if (res.status === "sync_in_progress") {
        toast.info("该会话仍在同步中，请稍后刷新");
        return;
      }
      setMeta((m) => ({
        ...m,
        synced_at: res.synced_at || new Date().toISOString(),
      }));
      toast.success(res.status === "already_synced" ? "该会话此前已同步" : "已同步到画像与知识库");
    } catch (e: unknown) {
      if (isCurrentSession()) toast.error("同步失败: " + (e instanceof Error ? e.message : String(e)));
    } finally {
      if (isCurrentSession()) setSyncing(false);
    }
  };

  return (
    <div className="sig-page flex-1 overflow-y-auto min-h-0 px-4 pt-5 pb-24 md:px-6 md:py-10 max-w-3xl mx-auto w-full">
      {meta.practice_target && sessionId && <PracticeComparison sessionId={sessionId} />}
      {meta.question_quality && (
        <div className="mb-4">
          <QuestionQualityNotice quality={meta.question_quality} />
        </div>
      )}
      {needsReevaluation && (
        <div
          role="alert"
          className="mb-6 flex flex-wrap items-center justify-between gap-3 rounded-[6px] border border-orange/35 bg-orange/8 px-4 py-3 text-sm animate-fade-in"
        >
          <div className="flex items-start gap-2.5 min-w-0 flex-1">
            <AlertTriangle size={16} className="text-orange shrink-0 mt-0.5" />
            <div className="min-w-0">
              <div className="font-medium text-text">
                {failedReviewPlaceholder ? "复盘评估未完成" : "部分已作答题目缺少有效评分"}
              </div>
              <p className="text-xs text-dim mt-0.5 leading-relaxed">
                你的原始作答记录已完整保留，可直接重新触发评估以生成完整评分与复盘。
              </p>
            </div>
          </div>
          <Button variant="default" size="sm" className="min-h-9 md:min-h-8 gap-1.5 shrink-0" onClick={handleReevaluate}>
            <RotateCcw size={14} /> 重新评估
          </Button>
        </div>
      )}
      <div className="mb-5 md:mb-8 animate-fade-in flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2 mb-2">
            {isJobPrep && <BriefcaseBusiness size={18} className="text-tertiary" />}
            {showDrill && !isJobPrep && !isRecording && <Sparkles size={18} className="text-primary" />}
            {isRecording && <BookOpen size={18} className="text-primary" />}
            <h1 className="sig-display text-2xl md:text-[28px]">
              {title}
              <span className="sig-accent-c">.</span>
            </h1>
          </div>
          <div className="text-sm text-dim sig-num truncate">Session: {sessionId}</div>
        </div>
        {canSync &&
          (synced ? (
            <Button
              variant="outline"
              size="sm"
              disabled
              className="min-h-9 md:min-h-8 gap-1 shrink-0"
              style={{ borderColor: "color-mix(in srgb, var(--green) 42%, transparent)", color: "var(--green)" }}
              title="已同步到用户画像与知识库"
            >
              <Check size={14} /> 已同步
            </Button>
          ) : (
            <Button
              variant="outline"
              size="sm"
              onClick={() => setShowSyncConfirm(true)}
              disabled={syncing}
              className="min-h-9 md:min-h-8 gap-1 shrink-0"
              title="将本次评估结果同步到用户画像与知识库（用于此前未计入的会话）"
            >
              <RefreshCw size={14} className={syncing ? "animate-spin" : ""} /> {syncing ? "同步中…" : "同步到画像"}
            </Button>
          ))}
      </div>

      <div className="stagger-children" key={`${sessionId || "review"}:${location.key}`}>
        {isRecording && !isRecordingDual ? (
          <SoloRecordingReviewSection topicsCovered={topicsCovered} overall={overall} />
        ) : isJobPrep ? (
          <JobPrepReviewSection
            scores={scores}
            overall={overall}
            questions={questions}
            answers={answers}
            meta={meta}
            sessionId={sessionId}
            cachedRefAnswers={refAnswersCache}
          />
        ) : showDrill ? (
          <DrillReviewSection
            scores={scores}
            overall={overall}
            questions={questions}
            answers={answers}
            topic={topic}
            topicName={displayTopicName}
            sessionId={sessionId}
            cachedRefAnswers={refAnswersCache}
            ragEvalMetrics={ragEvalMetrics}
          />
        ) : (
          <>
            <DimensionScores
              dimensionScores={stateData.dimension_scores || overall?.dimension_scores}
              avgScore={stateData.avg_score ?? overall?.avg_score}
              labels={RESUME_DIMENSION_LABELS}
            />
            <Card className="mb-6">
              <CardContent className="p-5 md:p-8 leading-[1.8] text-[15px]">
                <div className="md-content">
                  <Markdown>{review || ""}</Markdown>
                </div>
              </CardContent>
            </Card>

            {messages.length > 0 && (
              <div className="mb-6">
                <Button variant="outline" onClick={() => setShowTranscript(!showTranscript)} className="mr-3">
                  {showTranscript ? "收起面试记录" : "查看面试记录"}
                </Button>
                {showTranscript && (
                  <Card className="mt-4">
                    <CardContent className="p-4 md:p-6 md:max-h-[500px] md:overflow-y-auto">
                      {messages.map((msg, i) => (
                        <div key={i} className="py-2 border-b border-border text-sm leading-relaxed whitespace-pre-wrap break-words last:border-0">
                          <strong style={{ color: msg.role === "user" ? "var(--ai-glow)" : "var(--green)" }}>
                            {msg.role === "user" ? "你" : "面试官"}:
                          </strong>{" "}
                          {msg.content}
                        </div>
                      ))}
                    </CardContent>
                  </Card>
                )}
              </div>
            )}
          </>
        )}
      </div>

      {sessionId && <LearningReflection key={sessionId} sessionId={sessionId} />}
      <Button variant="outline" className="mt-6" onClick={() => navigate("/")}>
        返回首页
      </Button>

      <Dialog.Root open={showSyncConfirm} onOpenChange={(open) => { if (!syncing) setShowSyncConfirm(open); }}>
        <Dialog.Portal>
          <Dialog.Overlay className="fixed inset-0 z-[100]" style={{ background: "var(--sig-overlay)" }} />
          <Dialog.Content asChild>
            <Card interactive={false} className="sig-root fixed left-1/2 top-1/2 z-[101] w-[calc(100%-2rem)] max-w-sm max-h-[85dvh] overflow-y-auto -translate-x-1/2 -translate-y-1/2 p-5 sm:p-6 animate-fade-in focus:outline-none">
              <div className="space-y-4">
                <Dialog.Title className="text-base font-semibold">同步评估结果到画像</Dialog.Title>
                <Dialog.Description className="text-sm text-[color:var(--sig-dim)] leading-relaxed">
                  将本次评估结果同步到用户画像与知识库沉淀。仅在该会话的画像/知识库此前未更新时使用；已正常计入的会话请勿重复同步，以免重复计数。
                </Dialog.Description>
                <div className="flex justify-end gap-2 pt-2">
                  <Button variant="outline" size="sm" className="min-h-9 sm:min-h-8" onClick={() => setShowSyncConfirm(false)} disabled={syncing}>
                    取消
                  </Button>
                  <Button variant="default" size="sm" className="min-h-9 sm:min-h-8" onClick={() => void handleSync()} disabled={syncing}>
                    确认同步
                  </Button>
                </div>
              </div>
            </Card>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}
