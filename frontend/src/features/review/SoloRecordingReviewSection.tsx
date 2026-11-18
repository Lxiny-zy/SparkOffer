import { BookOpen } from "lucide-react";
import { Card, CardContent } from "@/components/ui/card";
import type { Overall } from "../../types/api";
import {
  HeroOverview,
  PointList,
  QMetaRow,
  SectionHeading,
  StatStrip,
  TimelineNode,
} from "./ReviewLayoutPrimitives";

export function SoloRecordingReviewSection({
  topicsCovered,
  overall,
}: {
  topicsCovered: any[];
  overall: Overall | null | undefined;
}) {
  const avgScore: number | string = overall?.avg_score ?? "-";

  return (
    <>
      <HeroOverview
        eyebrow="RECORDING REVIEW"
        title="录音复盘报告"
        subtitle="基于你提供的面试录音，AI 已完成转写与多维度分析"
        summary={overall?.summary}
        avgScore={avgScore}
        icon={<BookOpen size={14} className="text-primary" />}
      />

      {topicsCovered?.length > 0 && (
        <StatStrip
          items={[
            { label: "知识点", value: topicsCovered.length, unit: "项" },
            { label: "亮点", value: overall?.new_strong_points?.length || 0, unit: "条", accent: "var(--green)" },
            { label: "薄弱点", value: overall?.new_weak_points?.length || 0, unit: "条", accent: "var(--warning)" },
            { label: "综合", value: avgScore, unit: typeof avgScore === "number" ? "/10" : "" },
          ]}
        />
      )}

      <PointList title="薄弱点" items={overall?.new_weak_points} />
      <PointList title="亮点" items={overall?.new_strong_points} tone="green" />

      {topicsCovered?.length > 0 && (
        <div className="mb-6">
          <SectionHeading eyebrow="TOPICS COVERED" title="涉及知识点" count={topicsCovered.length} />
          <div className="relative">
            {topicsCovered.map((t: any, i: number) => (
              <TimelineNode
                key={i}
                index={i + 1}
                score={t.score}
                isLast={i === topicsCovered.length - 1}
              >
                <Card className="animate-fade-in">
                  <CardContent className="p-4 md:p-5">
                    <QMetaRow parts={["知识点", t.understanding]} />
                    <h4 className="text-[15px] font-semibold mb-2.5">{t.topic || "未知知识点"}</h4>
                    {t.assessment && (
                      <div className="text-sm leading-[1.7] text-text/90 bg-secondary/40 rounded-md px-3 py-2.5 mb-2">
                        {t.assessment}
                      </div>
                    )}
                    {t.errors?.length > 0 && (
                      <div className="text-[13px] text-red leading-relaxed mt-1">
                        <span className="font-semibold opacity-70">错误：</span>
                        {t.errors.join("、")}
                      </div>
                    )}
                    {t.missing?.length > 0 && (
                      <div className="text-[13px] text-dim leading-relaxed mt-1">
                        <span className="font-semibold opacity-70">遗漏：</span>
                        {t.missing.join("、")}
                      </div>
                    )}
                  </CardContent>
                </Card>
              </TimelineNode>
            ))}
          </div>
        </div>
      )}
    </>
  );
}
