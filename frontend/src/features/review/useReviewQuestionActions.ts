import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { addFavorite, getReferenceAnswer } from "../../api/interview";
import type { Question, Score } from "../../types/api";

export function useReviewQuestionActions({
  topic,
  sessionId,
  cachedRefAnswers,
  answerMap,
  fallbackTopicLabel = "",
}: {
  topic: string | null | undefined;
  sessionId: string | undefined;
  cachedRefAnswers?: Record<string, string>;
  answerMap: Record<string | number, string>;
  fallbackTopicLabel?: string;
}) {
  const scopeKey = sessionId || "__empty__";
  const [scopedRefAnswers, setScopedRefAnswers] = useState<Record<string, Record<string, string>>>({});
  const [scopedRefErrors, setScopedRefErrors] = useState<Record<string, Record<string, string>>>({});
  const [refLoading, setRefLoading] = useState<Record<string, boolean>>({});
  const [scopedFavorited, setScopedFavorited] = useState<Record<string, Record<string | number, boolean>>>({});
  const [favLoading, setFavLoading] = useState<Record<string | number, boolean>>({});
  const refInFlightRef = useRef<Set<string>>(new Set());
  const refControllersRef = useRef<Map<string, AbortController>>(new Map());
  const favInFlightRef = useRef<Set<string>>(new Set());
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    const controllers = refControllersRef.current;
    return () => {
      mountedRef.current = false;
      controllers.forEach((ctrl) => ctrl.abort());
      controllers.clear();
    };
  }, []);

  const localRefAnswers = scopedRefAnswers[scopeKey] || {};
  const refErrors = scopedRefErrors[scopeKey] || {};
  const favorited = scopedFavorited[scopeKey] || {};
  const refAnswers: Record<string, string> = {
    ...(cachedRefAnswers || {}),
    ...localRefAnswers,
  };

  const handleRefAnswer = async (qId: number | string, questionText: string, force: boolean = false) => {
    const lockKey = `${scopeKey}:${qId}`;
    if (!sessionId || refInFlightRef.current.has(lockKey) || (refAnswers[qId] && !force)) return;
    refInFlightRef.current.add(lockKey);
    refControllersRef.current.get(lockKey)?.abort();
    const controller = new AbortController();
    refControllersRef.current.set(lockKey, controller);
    setRefLoading((p) => ({ ...p, [qId]: true }));
    setScopedRefErrors((p) => {
      const current = p[scopeKey];
      if (!current || !(qId in current)) return p;
      const next = { ...current };
      delete next[qId];
      return { ...p, [scopeKey]: next };
    });
    try {
      const data = await getReferenceAnswer(
        topic || "",
        questionText,
        sessionId,
        qId,
        force,
        "full",
        undefined,
        controller.signal,
      );
      if (!mountedRef.current || controller.signal.aborted) return;
      setScopedRefAnswers((p) => ({
        ...p,
        [scopeKey]: { ...(p[scopeKey] || {}), [qId]: data.reference_answer },
      }));
    } catch (e: unknown) {
      if (
        !mountedRef.current ||
        controller.signal.aborted ||
        (e as { name?: string })?.name === "AbortError"
      ) {
        return;
      }
      const message = e instanceof Error ? e.message : "请求失败";
      setScopedRefErrors((p) => ({
        ...p,
        [scopeKey]: { ...(p[scopeKey] || {}), [qId]: message },
      }));
      toast.error("参考答案生成失败: " + message);
    } finally {
      if (refControllersRef.current.get(lockKey) === controller) {
        refControllersRef.current.delete(lockKey);
      }
      refInFlightRef.current.delete(lockKey);
      if (mountedRef.current) setRefLoading((p) => ({ ...p, [qId]: false }));
    }
  };

  const handleFavorite = async (q: Question, s: Partial<Score> | undefined) => {
    const lockKey = `${scopeKey}:${q.id}`;
    if (!sessionId || favorited[q.id] || favInFlightRef.current.has(lockKey)) return;
    favInFlightRef.current.add(lockKey);
    setFavLoading((p) => ({ ...p, [q.id]: true }));
    try {
      await addFavorite({
        session_id: sessionId,
        question: q.question,
        user_answer: answerMap[q.id] || "",
        reference_answer: refAnswers[q.id] || "",
        score: s?.score,
        assessment: s?.assessment || "",
        topic: topic || fallbackTopicLabel,
        difficulty: q.difficulty ? String(q.difficulty) : "",
      });
      setScopedFavorited((p) => ({
        ...p,
        [scopeKey]: { ...(p[scopeKey] || {}), [q.id]: true },
      }));
    } catch (e: unknown) {
      const message = e instanceof Error ? e.message : "请稍后重试";
      toast.error("收藏失败: " + message);
    } finally {
      favInFlightRef.current.delete(lockKey);
      setFavLoading((p) => ({ ...p, [q.id]: false }));
    }
  };

  return { refAnswers, refErrors, refLoading, handleRefAnswer, favorited, favLoading, handleFavorite };
}
