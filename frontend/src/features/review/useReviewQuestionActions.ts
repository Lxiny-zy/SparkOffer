import { useState } from "react";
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
  const [refLoading, setRefLoading] = useState<Record<string, boolean>>({});
  const [scopedFavorited, setScopedFavorited] = useState<Record<string, Record<string | number, boolean>>>({});
  const [favLoading, setFavLoading] = useState<Record<string | number, boolean>>({});

  const localRefAnswers = scopedRefAnswers[scopeKey] || {};
  const favorited = scopedFavorited[scopeKey] || {};
  const refAnswers: Record<string, string> = {
    ...(cachedRefAnswers || {}),
    ...localRefAnswers,
  };

  const handleRefAnswer = async (qId: number | string, questionText: string, force: boolean = false) => {
    if (!sessionId || (refAnswers[qId] && !force)) return;
    setRefLoading((p) => ({ ...p, [qId]: true }));
    try {
      const data = await getReferenceAnswer(topic || "", questionText, sessionId, qId, force);
      setScopedRefAnswers((p) => ({
        ...p,
        [scopeKey]: { ...(p[scopeKey] || {}), [qId]: data.reference_answer },
      }));
    } catch (e: unknown) {
      const message = e instanceof Error ? e.message : "请求失败";
      setScopedRefAnswers((p) => ({
        ...p,
        [scopeKey]: { ...(p[scopeKey] || {}), [qId]: "生成失败: " + message },
      }));
    }
    setRefLoading((p) => ({ ...p, [qId]: false }));
  };

  const handleFavorite = async (q: Question, s: Partial<Score> | undefined) => {
    if (!sessionId || favorited[q.id]) return;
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
      console.error("收藏失败:", e);
    }
    setFavLoading((p) => ({ ...p, [q.id]: false }));
  };

  return { refAnswers, refLoading, handleRefAnswer, favorited, favLoading, handleFavorite };
}
