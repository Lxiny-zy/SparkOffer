import { BookOpen, BriefcaseBusiness, RefreshCw, Star } from "lucide-react";
import { Markdown } from "../../components/ChatBubble";
import { formatQuestionLabel } from "@/lib/question";
import { getScoreBand } from "@/lib/badge-presets";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import type { Overall, Question, Score } from "../../types/api";
import {
  DimensionScores,
  PointList,
  ScorePill,
} from "./ReviewLayoutPrimitives";
import { JOB_PREP_DIMENSION_LABELS } from "./reviewUtils";
import { useReviewQuestionActions } from "./useReviewQuestionActions";

export interface JobPrepReviewProps {
  scores: Score[] | null | undefined;
  overall: Overall | null | undefined;
  questions: Question[] | null | undefined;
  answers: { question_id: number | string; answer: string }[] | null | undefined;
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
  const scoreMap: Record<string | number, Score> = {};
  for (const s of scores || []) scoreMap[s.question_id] = s;
  const avgScore = overall?.avg_score ?? "-";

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
      <Card className="mb-6">
        <CardContent className="p-5 md:p-8">
          <div className="flex items-start justify-between gap-4 flex-wrap mb-4">
            <div>
              <div className="flex items-center gap-2 mb-2">
                <BriefcaseBusiness size={18} className="text-tertiary" />
                <span className="text-lg font-semibold">
                  {meta?.company ? `${meta.company} · ` : ""}
                  {meta?.position || "目标岗位"}
                </span>
              </div>
              {meta?.preview?.role_summary && (
                <div className="text-sm text-dim leading-relaxed">{meta.preview.role_summary}</div>
              )}
            </div>
            <div className="text-right">
              <div
                className="sig-num text-[32px] font-bold"
                style={{ color: typeof avgScore === "number" ? getScoreBand(avgScore).color : "var(--text)" }}
              >
                {avgScore}
              </div>
              <div className="sig-mono text-xs text-dim">/10</div>
            </div>
          </div>

          {overall?.summary && <div className="text-[15px] leading-[1.8] text-text mb-4">{overall.summary}</div>}
          {overall?.role_fit_summary && (
            <div className="rounded-md bg-tertiary/8 border border-tertiary/20 px-4 py-3 text-sm leading-relaxed">
              <div className="text-[13px] font-semibold text-tertiary mb-1.5">岗位匹配判断</div>
              {overall.role_fit_summary}
            </div>
          )}

          <div className="flex flex-wrap gap-3 mt-4">
            <Badge variant="secondary">共 {questions?.length || 0} 题</Badge>
            <Badge variant="secondary">已答 {answers?.filter((a) => a.answer).length || 0} 题</Badge>
            <Badge variant={meta?.use_resume ? "blue" : "secondary"}>
              {meta?.use_resume ? "JD + 简历联动" : "仅 JD"}
            </Badge>
          </div>
        </CardContent>
      </Card>

      <DimensionScores
        dimensionScores={overall?.dimension_scores}
        avgScore={overall?.avg_score}
        labels={JOB_PREP_DIMENSION_LABELS}
      />

      <PointList title="高风险追问点" items={(overall as Record<string, any> | null | undefined)?.interviewer_hotspots} tone="blue" />
      <PointList title="面试前优先补强" items={(overall as Record<string, any> | null | undefined)?.prep_priorities} />
      <PointList title="薄弱点" items={overall?.new_weak_points} />
      <PointList title="亮点" items={overall?.new_strong_points} tone="green" />

      <div className="text-base font-semibold mb-3 text-text">逐题复盘</div>
      <div className="flex flex-col gap-4">
        {(questions || []).map((q) => {
          const s: Record<string, any> = scoreMap[q.id] || {};
          const hasScore = s.score != null || (s.assessment && s.assessment !== "未作答");
          const answer = answerMap[q.id] || (hasScore ? "（答案未能恢复）" : "");
          const isSkipped = !answer;

          return (
            <Card key={q.id} className={isSkipped ? "opacity-60" : "animate-fade-in"}>
              <CardContent className="p-4 md:p-6">
                <div className="flex items-center justify-between gap-3 mb-3 flex-wrap">
                  <div className="flex items-center gap-2 flex-wrap">
                    <Badge variant="outline" className="text-primary border-primary/30">
                      {formatQuestionLabel(q.id)}
                    </Badge>
                    {q.category && <Badge variant="blue">{q.category}</Badge>}
                    {q.focus_area && <Badge variant="secondary">{q.focus_area}</Badge>}
                  </div>
                  <ScorePill score={isSkipped ? null : s.score} />
                </div>

                <div className="text-[15px] font-medium leading-relaxed mb-3 md-content question-md">
                  <Markdown>{q.question}</Markdown>
                </div>

                {q.intent && (
                  <div className="mb-3 rounded-md bg-secondary px-3.5 py-3 text-sm text-dim leading-relaxed">
                    <span className="font-medium text-text">面试官在看什么：</span> {q.intent}
                  </div>
                )}

                {isSkipped ? (
                  <div className="text-[13px] text-dim">未作答</div>
                ) : (
                  <>
                    <div className="bg-secondary rounded-md px-3 py-3 md:px-4 mb-3">
                      <div className="text-xs font-semibold text-dim mb-1.5 opacity-70">你的回答</div>
                      <div className="md-content text-sm leading-relaxed">
                        <Markdown>{answer}</Markdown>
                      </div>
                    </div>

                    {s.role_expectation && (
                      <div className="text-sm leading-[1.7] text-dim mb-2">
                        <strong className="text-xs opacity-60">岗位在看什么: </strong>
                        {s.role_expectation}
                      </div>
                    )}
                    {s.assessment && (
                      <div className="text-sm leading-[1.7] text-text mb-2">
                        <strong className="text-xs opacity-60">点评: </strong>
                        {s.assessment}
                      </div>
                    )}
                    {s.improvement && (
                      <div className="text-sm leading-[1.7] text-primary bg-primary/8 rounded-md px-3 py-2.5 mb-2">
                        <strong className="text-xs opacity-70">改进建议: </strong>
                        {s.improvement}
                      </div>
                    )}
                    {s.understanding && (
                      <div className="text-[13px] text-dim italic mb-1">理解程度: {s.understanding}</div>
                    )}
                    {s.key_missing?.length > 0 && (
                      <div className="text-[13px] text-red leading-normal">遗漏关键点: {s.key_missing.join("、")}</div>
                    )}
                  </>
                )}

                <div className="mt-3 pt-3 border-t border-border/50 flex items-center gap-1 flex-wrap">
                  {!refAnswers[q.id] && (
                    <Button
                      variant="ghost"
                      size="sm"
                      className="text-primary"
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
                    className={favorited[q.id] ? "text-orange" : "text-dim"}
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
                        className="text-dim h-6 px-2 text-xs"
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
          );
        })}
      </div>
    </>
  );
}
