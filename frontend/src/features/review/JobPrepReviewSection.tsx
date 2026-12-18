import { BookOpen, BriefcaseBusiness, RefreshCw, Star } from "lucide-react";
import { Markdown } from "../../components/ChatBubble";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import type { Overall, Question, Score } from "../../types/api";
import {
  DimensionScores,
  HeroOverview,
  PointList,
  QMetaRow,
  SectionHeading,
  StatStrip,
  TimelineNode,
} from "./ReviewLayoutPrimitives";
import { JOB_PREP_DIMENSION_LABELS } from "./reviewUtils";
import { useReviewQuestionActions } from "./useReviewQuestionActions";

export interface JobPrepReviewProps {
  scores: Score[] | null | undefined;
  overall: Overall | null | undefined;
  questions: Question[] | null | undefined;
  answers: { question_id: number | string; answer: string; inferred?: boolean }[] | null | undefined;
  meta: Record<string, any>;
  sessionId: string | undefined;
  cachedRefAnswers?: Record<string, string>;
}

export function JobPrepReviewSection({
  scores,
  overall,
  questions,
  answers,
  meta,
  sessionId,
  cachedRefAnswers,
}: JobPrepReviewProps) {
  const answerMap: Record<string | number, string> = {};
  for (const a of answers || []) answerMap[a.question_id] = a.answer;
  const inferredAnswerIds = new Set((answers || []).filter(a => a.inferred).map(a => String(a.question_id)));
  const scoreMap: Record<string | number, Score> = {};
  for (const s of scores || []) scoreMap[s.question_id] = s;
  const avgScore = overall?.avg_score ?? "-";
  const totalQ = questions?.length || 0;
  const answered = answers?.filter((a) => a.answer).length || 0;
  const skipped = totalQ - answered;

  const { refAnswers, refLoading, handleRefAnswer, favorited, favLoading, handleFavorite } =
    useReviewQuestionActions({
      topic: "",
      sessionId,
      cachedRefAnswers,
      answerMap,
      fallbackTopicLabel: meta?.position || "",
    });

  return (
    <>
      <HeroOverview
        eyebrow="JOB PREP REVIEW"
        title={`${meta?.company ? `${meta.company} · ` : ""}${meta?.position || "目标岗位"}`}
        subtitle={meta?.preview?.role_summary}
        summary={overall?.summary}
        avgScore={avgScore}
        icon={<BriefcaseBusiness size={14} className="text-tertiary" />}
        accent="tertiary"
        rightExtra={
          overall?.role_fit_summary ? (
            <div className="rounded-md bg-tertiary/8 border border-tertiary/20 px-4 py-3 text-sm leading-relaxed">
              <div className="sig-kicker text-tertiary mb-1.5">ROLE FIT</div>
              <div>{overall.role_fit_summary}</div>
            </div>
          ) : undefined
        }
      />

      <StatStrip
        items={[
          { label: "题目", value: totalQ, unit: "题" },
          { label: "已答", value: answered, unit: "题", accent: "var(--green)" },
          { label: "跳过", value: skipped, unit: "题", accent: skipped > 0 ? "var(--warning)" : undefined },
          { label: "模式", value: meta?.use_resume ? "JD+简历" : "仅 JD", accent: meta?.use_resume ? "var(--tertiary)" : undefined },
        ]}
      />

      <DimensionScores
        dimensionScores={overall?.dimension_scores}
        avgScore={overall?.avg_score}
        labels={JOB_PREP_DIMENSION_LABELS}
      />

      <PointList title="高风险追问点" items={(overall as Record<string, any> | null | undefined)?.interviewer_hotspots} tone="blue" />
      <PointList title="面试前优先补强" items={(overall as Record<string, any> | null | undefined)?.prep_priorities} />
      <PointList title="薄弱点" items={overall?.new_weak_points} />
      <PointList title="亮点" items={overall?.new_strong_points} tone="green" />

      <SectionHeading eyebrow="QUESTION TIMELINE" title="逐题复盘" count={totalQ} accent="var(--tertiary)" />

      <div className="relative">
        {(questions || []).map((q, idx) => {
          const s: Record<string, any> = scoreMap[q.id] || {};
          const hasScore = s.score != null || (s.assessment && s.assessment !== "未作答");
          const answer = answerMap[q.id] || (hasScore ? "（答案未能恢复）" : "");
          const inferredAnswer = inferredAnswerIds.has(String(q.id));
          const isSkipped = !answer;
          const isLast = idx === totalQ - 1;

          return (
            <TimelineNode key={q.id} index={q.id} score={s.score} isSkipped={isSkipped} isLast={isLast}>
              {isSkipped ? (
                <Card className="animate-fade-in">
                  <CardContent className="p-4 flex items-center justify-between gap-3">
                    <div className="min-w-0">
                      <QMetaRow parts={["跳过", q.category, q.focus_area]} />
                      <p className="text-sm text-dim truncate">{q.question}</p>
                    </div>
                    <span className="sig-kicker shrink-0">未作答</span>
                  </CardContent>
                </Card>
              ) : (
                <Card className="animate-fade-in">
                  <CardContent className="p-4 md:p-5">
                    <QMetaRow parts={[q.category, q.focus_area, q.difficulty ? `难度 ${q.difficulty}/5` : null]} />
                    <div className="md-content question-md text-[15px] md:text-base leading-relaxed mb-3">
                      <Markdown>{q.question}</Markdown>
                    </div>

                    {q.intent && (
                      <div className="mb-3 rounded-md bg-secondary/60 px-3.5 py-2.5 text-sm text-dim leading-relaxed">
                        <span className="font-medium text-text">面试官在看什么：</span>
                        {q.intent}
                      </div>
                    )}

                    <div className="bg-secondary/60 rounded-md px-3.5 py-3 mb-3 border-l-2 border-primary/40">
                      <div className="sig-kicker mb-1.5 flex items-center gap-2">
                        <span>YOUR ANSWER</span>
                        {inferredAnswer && <span className="normal-case tracking-normal text-warning">旧记录：按题干匹配</span>}
                      </div>
                      <div className="md-content text-sm leading-relaxed text-text/90">
                        <Markdown>{answer}</Markdown>
                      </div>
                    </div>

                    {s.role_expectation && (
                      <div className="mb-2.5">
                        <div className="sig-kicker mb-1">ROLE EXPECTATION</div>
                        <p className="text-sm leading-[1.7] text-dim">{s.role_expectation}</p>
                      </div>
                    )}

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
