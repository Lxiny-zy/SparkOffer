import { BookOpen, RefreshCw, Sparkles, Star } from "lucide-react";
import { Markdown } from "../../components/ChatBubble";
import { MetricInfoTooltip } from "@/components/MetricInfoTooltip";
import { metricColorVar } from "@/lib/metrics";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import type { RAGEvalMetrics } from "../../api/interview";
import type { Overall, Question, Score } from "../../types/api";
import {
  HeroOverview,
  PointList,
  QMetaRow,
  SectionHeading,
  StatStrip,
  TimelineNode,
} from "./ReviewLayoutPrimitives";
import { useReviewQuestionActions } from "./useReviewQuestionActions";

export interface DrillReviewProps {
  scores: Score[] | null | undefined;
  overall: Overall | null | undefined;
  questions: Question[] | null | undefined;
  answers: { question_id: number | string; answer: string; inferred?: boolean }[] | null | undefined;
  topic: string | null | undefined;
  topicName?: string | null;
  sessionId: string | undefined;
  cachedRefAnswers: Record<string, string>;
  ragEvalMetrics?: RAGEvalMetrics | null;
}

function RAGQualityBadge({
  value,
  label,
  metricKey,
}: {
  value: number | null | undefined;
  label: string;
  metricKey?: string;
}) {
  if (value == null || !Number.isFinite(value)) return null;
  const pct = Math.round(value);
  const color = metricColorVar(value / 100, metricKey);
  const badge = (
    <div className="sig-card flex flex-col items-center gap-1 px-3 py-2.5 min-w-[80px]">
      <span className="text-[11px] text-muted-fg">{label}</span>
      <span className="sig-num text-lg font-semibold" style={{ color }}>
        {pct}%
      </span>
      <div className="w-full h-1 bg-muted overflow-hidden">
        <div className="h-full transition-all duration-500" style={{ width: `${pct}%`, background: color }} />
      </div>
    </div>
  );
  return metricKey ? (
    <MetricInfoTooltip metricKey={metricKey} label={label}>
      {badge}
    </MetricInfoTooltip>
  ) : (
    badge
  );
}

export function DrillReviewSection({
  scores,
  overall,
  questions,
  answers,
  topic,
  topicName,
  sessionId,
  cachedRefAnswers,
  ragEvalMetrics,
}: DrillReviewProps) {
  const answerMap: Record<string | number, string> = {};
  for (const a of answers || []) answerMap[a.question_id] = a.answer;
  const inferredAnswerIds = new Set((answers || []).filter(a => a.inferred).map(a => String(a.question_id)));
  const scoreMap: Record<string | number, Score> = {};
  for (const s of scores || []) scoreMap[s.question_id] = s;

  const { refAnswers, refLoading, handleRefAnswer, favorited, favLoading, handleFavorite } =
    useReviewQuestionActions({ topic, sessionId, cachedRefAnswers, answerMap });

  const avgScore: number | string = overall?.avg_score ?? "-";
  const totalQ = questions?.length || 0;
  const answered = answers?.filter((a) => a.answer).length || 0;
  const skipped = totalQ - answered;

  return (
    <>
      <HeroOverview
        eyebrow="DRILL REVIEW"
        title={(topicName || topic) ? `${topicName || topic} · 训练复盘` : "训练复盘"}
        subtitle="逐题点评、改进建议与参考答案，按时间线查看"
        summary={overall?.summary}
        avgScore={avgScore}
        icon={<Sparkles size={14} className="text-primary" />}
      />

      <StatStrip
        items={[
          { label: "题目", value: totalQ, unit: "题" },
          { label: "已答", value: answered, unit: "题", accent: "var(--green)" },
          { label: "跳过", value: skipped, unit: "题", accent: skipped > 0 ? "var(--warning)" : undefined },
          { label: "综合", value: avgScore, unit: typeof avgScore === "number" ? "/10" : "" },
        ]}
      />

      {ragEvalMetrics && (
        <div className="mb-4 animate-fade-in">
          <div className="sig-kicker mb-2">RAG 质量</div>
          <div className="grid grid-cols-3 gap-2">
            <RAGQualityBadge label="忠实度" value={ragEvalMetrics.faithfulness} metricKey="online_faithfulness" />
            <RAGQualityBadge label="切题度" value={ragEvalMetrics.answer_relevance} metricKey="answer_relevance" />
            <RAGQualityBadge label="综合质量" value={ragEvalMetrics.answer_correctness} metricKey="online_answer_correctness" />
          </div>
        </div>
      )}

      <PointList title="薄弱点" items={overall?.new_weak_points} />
      <PointList title="亮点" items={overall?.new_strong_points} tone="green" />

      <SectionHeading eyebrow="QUESTION TIMELINE" title="逐题复盘" count={totalQ} />

      <div className="relative">
        {(questions || []).map((q, idx) => {
          const s: Partial<Score> & { key_missing?: string[] } = scoreMap[q.id] || {};
          const hasScore = s.score != null || (s.assessment && s.assessment !== "未作答");
          const answer = answerMap[q.id] || (hasScore ? "（答案未能恢复）" : "");
          const inferredAnswer = inferredAnswerIds.has(String(q.id));
          const isSkipped = !answer;
          const isLast = idx === (questions?.length || 0) - 1;

          return (
            <TimelineNode key={q.id} index={q.id} score={s.score} isSkipped={isSkipped} isLast={isLast}>
              {isSkipped ? (
                <Card className="animate-fade-in">
                  <CardContent className="p-4 flex items-center justify-between gap-3">
                    <div className="min-w-0">
                      <QMetaRow parts={["跳过", q.focus_area]} />
                      <p className="text-sm text-dim truncate">{q.question}</p>
                    </div>
                    <span className="sig-kicker shrink-0">未作答</span>
                  </CardContent>
                </Card>
              ) : (
                <Card className="animate-fade-in">
                  <CardContent className="p-4 md:p-5">
                    <QMetaRow parts={[q.focus_area, q.difficulty ? `难度 ${q.difficulty}/5` : null]} />
                    <div className="md-content question-md text-[15px] md:text-base leading-relaxed mb-3">
                      <Markdown>{q.question}</Markdown>
                    </div>

                    <div className="bg-secondary/60 rounded-md px-3.5 py-3 mb-3 border-l-2 border-primary/40">
                      <div className="sig-kicker mb-1.5 flex items-center gap-2">
                        <span>YOUR ANSWER</span>
                        {inferredAnswer && <span className="normal-case tracking-normal text-warning">旧记录：按题干匹配</span>}
                      </div>
                      <div className="md-content text-sm leading-relaxed text-text/90">
                        <Markdown>{answer}</Markdown>
                      </div>
                    </div>

                    {s.assessment && s.assessment !== "未作答" && (
                      <div className="mb-2.5">
                        <div className="sig-kicker mb-1">AI ASSESSMENT</div>
                        <p className="text-sm leading-[1.7] text-text/90">{s.assessment}</p>
                      </div>
                    )}

                    {s.improvement && (
                      <div className="rounded-md px-3.5 py-2.5 mb-2 border border-primary/25 bg-primary/6">
                        <div className="sig-kicker text-primary mb-1">SUGGESTION</div>
                        <p className="text-sm leading-[1.7] text-primary">{s.improvement}</p>
                      </div>
                    )}

                    {(s.understanding || (s.key_missing && s.key_missing.length > 0)) && (
                      <div className="grid grid-cols-1 md:grid-cols-2 gap-2 mt-2">
                        {s.understanding && s.understanding !== "未作答" && (
                          <div className="text-[12px] text-dim leading-relaxed">
                            <span className="font-semibold opacity-70">理解程度：</span>
                            {s.understanding}
                          </div>
                        )}
                        {s.key_missing && s.key_missing.length > 0 && (
                          <div className="text-[12px] text-red/90 leading-relaxed">
                            <span className="font-semibold opacity-70">遗漏关键点：</span>
                            {s.key_missing.join("、")}
                          </div>
                        )}
                      </div>
                    )}

                    {ragEvalMetrics?.per_question && (() => {
                      const pq = ragEvalMetrics.per_question.find((r) => String(r.question_id) === String(q.id));
                      if (!pq) return null;
                      return (
                        <div className="flex gap-2 mt-2 text-[11px]">
                          {pq.faithfulness != null && (
                            <Badge
                              variant="outline"
                              className="font-mono text-[10px] gap-1"
                              style={{
                                borderColor: metricColorVar(pq.faithfulness / 10, "online_faithfulness"),
                                color: metricColorVar(pq.faithfulness / 10, "online_faithfulness"),
                              }}
                            >
                              忠实 {pq.faithfulness}/10
                            </Badge>
                          )}
                          {pq.answer_relevance != null && (
                            <Badge
                              variant="outline"
                              className="font-mono text-[10px] gap-1"
                              style={{
                                borderColor: metricColorVar(pq.answer_relevance / 10, "answer_relevance"),
                                color: metricColorVar(pq.answer_relevance / 10, "answer_relevance"),
                              }}
                            >
                              切题 {pq.answer_relevance}/10
                            </Badge>
                          )}
                        </div>
                      );
                    })()}

                    <div className="mt-3 pt-3 border-t border-border/50 flex items-center gap-1 flex-wrap">
                      {!refAnswers[q.id] && (
                        <Button
                          variant="ghost"
                          size="sm"
                          className="min-h-9 md:min-h-8 text-primary"
                          onClick={() => void handleRefAnswer(q.id, q.question)}
                          disabled={refLoading[q.id]}
                        >
                          <BookOpen size={13} />
                          {refLoading[q.id] ? "正在生成参考答案..." : "查看参考答案"}
                        </Button>
                      )}
                      <Button
                        variant="ghost"
                        size="sm"
                        className={`min-h-9 md:min-h-8 ${favorited[q.id] ? "text-orange" : "text-dim"}`}
                        onClick={() => void handleFavorite(q, s)}
                        disabled={favLoading[q.id] || favorited[q.id]}
                      >
                        <Star size={13} className={favorited[q.id] ? "fill-orange" : ""} />
                        {favorited[q.id] ? "已收藏" : "收藏"}
                      </Button>
                    </div>

                    {refAnswers[q.id] && (
                      <div className="text-sm leading-[1.8] mt-2">
                        <div className="text-xs font-semibold text-dim mb-2 flex items-center justify-between">
                          <span className="flex items-center gap-1.5">
                            <BookOpen size={13} /> 参考答案
                          </span>
                          <Button
                            variant="ghost"
                            size="sm"
                            className="text-dim h-8 md:h-6 px-2.5 md:px-2 text-xs"
                            onClick={() => void handleRefAnswer(q.id, q.question, true)}
                            disabled={refLoading[q.id]}
                          >
                            <RefreshCw size={11} className={refLoading[q.id] ? "animate-spin" : ""} />
                            重新生成
                          </Button>
                        </div>
                        <div className="md-content bg-secondary/60 rounded-md px-3.5 py-3">
                          <Markdown>{refAnswers[q.id]}</Markdown>
                        </div>
                      </div>
                    )}
                  </CardContent>
                </Card>
              )}
            </TimelineNode>
          );
        })}
      </div>
    </>
  );
}
