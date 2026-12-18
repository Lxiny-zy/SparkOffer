import { useRef, useState } from "react";
import {
  AlertTriangle,
  BookOpen,
  ChevronDown,
  ChevronRight,
  FileText,
  Loader2,
  RefreshCw,
  Sparkles,
  Target,
  Upload,
  Wand2,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { cn } from "@/lib/utils";
import {
  MAX_SUPPLEMENT_POINTS,
  type BindingMethod,
  type ResumeIndexAnchor,
  type ResumeIndexPoint,
  type ResumeIndexState,
  type ResumePointPriority,
} from "../api/knowledgeTraining";

export interface ResumeScope {
  anchorId?: string;
  pointId?: string;
}

interface Props {
  state: ResumeIndexState | null;
  loading: boolean;
  building: boolean;
  buildProgress: string;
  uploading: boolean;
  generating?: boolean;
  scope: ResumeScope;
  onScopeChange: (scope: ResumeScope) => void;
  onUpload: (file: File) => void;
  onBuild: () => void;
  /** AI-write knowledge for gap points; all gaps (by priority) when omitted. */
  onSupplement: (pointIds?: string[]) => void;
}

const PRIORITY_LABEL: Record<ResumePointPriority, string> = { high: "必问", medium: "常问", low: "可能" };
const PRIORITY_CLASS: Record<ResumePointPriority, string> = {
  high: "border-red/40 bg-red/10 text-red",
  medium: "border-orange/40 bg-orange/10 text-orange",
  low: "border-border bg-secondary/40 text-dim",
};
const KIND_LABEL: Record<ResumeIndexAnchor["kind"], string> = {
  project: "项目",
  experience: "经历",
  skill: "技能",
  education: "教育",
};
const METHOD_LABEL: Record<BindingMethod, string> = {
  verified: "AI 校验绑定",
  mixed: "多种绑定方式",
  lexical: "仅关键词匹配",
  ai_supplement: "AI 补写知识",
  none: "无绑定",
};

function formatTime(value: string | null): string {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleString();
}

function PriorityBadge({ priority }: { priority: ResumePointPriority }) {
  return (
    <Badge variant="outline" className={cn("shrink-0 text-[10px]", PRIORITY_CLASS[priority])}>
      {PRIORITY_LABEL[priority]}
    </Badge>
  );
}

function GapRow({ point, busy, onSupplement }: { point: ResumeIndexPoint; busy: boolean; onSupplement: () => void }) {
  return (
    <div
      className="w-full rounded-md border border-dashed border-orange/40 bg-orange/5 px-3 py-2 text-sm"
      title="知识库中没有对应内容，可让 AI 补写一份知识笔记后出卡"
    >
      <div className="flex flex-wrap items-center gap-1.5 sm:flex-nowrap sm:gap-2">
        <PriorityBadge priority={point.priority} />
        <span className="min-w-0 flex-1 basis-[calc(100%-3.5rem)] sm:basis-auto break-words sm:truncate">{point.name}</span>
        <Badge variant="outline" className="shrink-0 border-orange/40 text-[10px] text-orange">知识库缺口</Badge>
        <Button
          size="sm"
          variant="outline"
          className="ml-auto sm:ml-0 h-8 sm:h-7 shrink-0 px-2.5 sm:px-2 text-xs"
          disabled={busy}
          onClick={onSupplement}
          aria-label={`AI 补写：${point.name}`}
        >
          <Wand2 size={12} />
          AI 补写
        </Button>
      </div>
      {point.why && <div className="mt-1 line-clamp-2 text-xs leading-5 text-dim">{point.why}</div>}
    </div>
  );
}

function PointRow({ point, selected, onSelect }: { point: ResumeIndexPoint; selected: boolean; onSelect: () => void }) {
  const topics = Array.from(new Set(point.bindings.map((b) => b.topic_name)));
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={selected}
      title={point.why}
      className={cn(
        "w-full rounded-md border px-3 py-2 text-left text-sm transition-colors",
        selected ? "border-primary bg-primary/10" : "border-border/70 bg-secondary/10 hover:bg-secondary/40",
      )}
    >
      <div className="flex items-center gap-2">
        <PriorityBadge priority={point.priority} />
        <span className="min-w-0 flex-1 truncate">{point.name}</span>
        <span className="shrink-0 font-mono text-[11px] text-dim">
          {point.card_stats.known}/{point.card_stats.cards} 卡
        </span>
      </div>
      {point.why && <div className="mt-1 line-clamp-2 text-xs leading-5 text-dim">{point.why}</div>}
      <div className="mt-1 flex flex-wrap items-center gap-1 text-[11px] text-dim">
        <BookOpen size={11} />
        {topics.join(" · ")} · {point.bindings.length} 个章节
        {point.binding_method === "lexical" && <span className="text-orange">（关键词匹配）</span>}
        {point.binding_method === "ai_supplement" && (
          <Badge variant="outline" className="ml-1 border-primary/40 text-[10px] text-primary">AI 补写</Badge>
        )}
      </div>
    </button>
  );
}

export default function ResumeCardIndexPanel({
  state,
  loading,
  building,
  buildProgress,
  uploading,
  generating = false,
  scope,
  onScopeChange,
  onUpload,
  onBuild,
  onSupplement,
}: Props) {
  const fileInput = useRef<HTMLInputElement>(null);
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const index = state?.index ?? null;
  const resume = state?.resume ?? null;
  const busy = building || uploading || generating;
  const stale = state?.stale;
  const gapCount = index?.stats.gap_points ?? 0;

  const pickFile = () => fileInput.current?.click();

  return (
    <Card interactive={false}>
      <CardContent className="space-y-4 p-4 md:p-6">
        <input
          ref={fileInput}
          type="file"
          accept="application/pdf,.pdf"
          className="hidden"
          aria-label="上传简历 PDF"
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = "";
            if (file) onUpload(file);
          }}
        />

        <div className="flex flex-col gap-3 md:flex-row md:items-start md:justify-between">
          <div className="min-w-0">
            <div className="mb-1 flex items-center gap-2 text-base font-semibold">
              <Target size={17} className="text-primary" />
              简历知识索引
            </div>
            <p className="max-w-xl text-sm leading-6 text-dim">
              上传简历后，AI 会深度分析其中的项目、经历与技能，推断面试官会追问的知识点，
              再与账户下全部知识库逐一绑定，按简历生成更有针对性的知识卡片。
            </p>
          </div>
          <div className="flex shrink-0 flex-wrap gap-2">
            <Button variant="outline" size="sm" onClick={pickFile} disabled={busy}>
              {uploading ? <Loader2 className="animate-spin" /> : <Upload />}
              {resume ? "更换简历" : "上传简历"}
            </Button>
            <Button size="sm" onClick={onBuild} disabled={busy || !resume}>
              {building ? <Loader2 className="animate-spin" /> : index ? <RefreshCw /> : <Sparkles />}
              {index ? "重建索引" : "构建索引"}
            </Button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-3 rounded-md border border-border/70 bg-secondary/20 px-3 py-2 text-xs text-dim">
          <span className="flex items-center gap-1.5 text-text">
            <FileText size={13} />
            {resume ? resume.filename : "尚未上传简历"}
          </span>
          {state?.built_at && <span>索引更新于 {formatTime(state.built_at)}</span>}
          {index && <Badge variant="outline" className="text-[10px]">{METHOD_LABEL[index.binding_method]}</Badge>}
          {loading && <Loader2 size={13} className="animate-spin" />}
        </div>

        {building && (
          <div className="flex items-center gap-2 rounded-md border border-primary/30 bg-primary/5 px-3 py-2 text-sm text-primary">
            <Loader2 size={14} className="animate-spin" />
            <span>{buildProgress || "正在处理简历知识索引…"}</span>
          </div>
        )}
        {!building && state?.build.status === "failed" && state.build.error && (
          <div className="flex items-start gap-2 rounded-md border border-red/30 bg-red/10 px-3 py-2 text-sm text-red">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
            <span>
              最近一次任务失败：{state.build.error}
              {index ? "（仍在使用上一次成功的索引）" : ""}
            </span>
          </div>
        )}
        {!building && index && (stale?.resume_changed || stale?.knowledge_changed) && (
          <div className="flex items-start gap-2 rounded-md border border-orange/30 bg-orange/10 px-3 py-2 text-sm text-orange">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
            <span>
              {stale?.resume_changed ? "简历已更换" : "知识库内容有变化"}，当前索引可能已过期，建议重建索引。
            </span>
          </div>
        )}

          {!index ? (
          <div className="rounded-md border border-dashed border-border px-4 py-10 text-center text-sm leading-6 text-dim">
            {resume
              ? "简历已上传，点击「构建索引」开始深度分析（约需 1-3 分钟，可离开页面，构建会在后台继续）。"
              : "先上传一份文字版 PDF 简历（扫描件无法提取文字，文件大小不超过 30MB）。"}
          </div>
        ) : (
          <>
            {index.candidate_summary && (
              <div className="text-sm leading-6">
                <span className="mr-2 font-semibold">画像</span>
                <span className="text-text/90">{index.candidate_summary}</span>
                {index.target_roles.length > 0 && (
                  <span className="ml-2 inline-flex flex-wrap gap-1 align-middle">
                    {index.target_roles.map((role) => (
                      <Badge key={role} variant="blue" className="text-[10px]">{role}</Badge>
                    ))}
                  </span>
                )}
              </div>
            )}

            <div className="grid grid-cols-2 gap-2 text-center text-xs sm:grid-cols-5">
              {[
                ["简历锚点", index.stats.anchors],
                ["追问知识点", index.stats.points],
                ["已绑定", index.stats.bound_points],
                ["知识库缺口", index.stats.gap_points],
                ["已生成卡片", index.card_totals.cards],
              ].map(([label, value]) => (
                <div key={label} className="rounded-md border border-border/70 bg-secondary/20 px-2 py-2 last:col-span-2 sm:last:col-span-1">
                  <div className="font-mono text-base text-text">{value}</div>
                  <div className="text-dim">{label}</div>
                </div>
              ))}
            </div>

            {gapCount > 0 && (
              <div className="flex flex-col gap-2 rounded-md border border-orange/30 bg-orange/5 px-3 py-2 sm:flex-row sm:items-center sm:justify-between">
                <p className="text-xs leading-5 text-dim">
                  {gapCount} 个知识点在知识库里没有对应内容。AI 补写的笔记会存入知识库「简历补充知识」模块并自动绑定出卡，
                  可在知识库中查看和修改，建议核对。
                </p>
                <Button
                  size="sm"
                  variant="outline"
                  className="shrink-0"
                  disabled={busy}
                  onClick={() => onSupplement()}
                  title={gapCount > MAX_SUPPLEMENT_POINTS
                    ? `单次最多补写 ${MAX_SUPPLEMENT_POINTS} 个，按优先级处理，剩余可再次补写`
                    : undefined}
                >
                  <Wand2 />
                  AI 补写缺口（{Math.min(gapCount, MAX_SUPPLEMENT_POINTS)}）
                </Button>
              </div>
            )}

            {Object.keys(index.stats.topics).length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5 text-xs text-dim">
                <span>覆盖知识库：</span>
                {Object.entries(index.stats.topics).map(([key, info]) => (
                  <Badge key={key} variant="outline" className="text-[10px]">
                    {info.name} · {info.points}
                  </Badge>
                ))}
              </div>
            )}

            {index.warnings.length > 0 && (
              <ul className="space-y-1 text-xs text-orange">
                {index.warnings.map((w) => <li key={w}>· {w}</li>)}
              </ul>
            )}

            <div className="flex flex-wrap items-center gap-2 border-t border-border pt-3 text-sm">
              <span className="text-dim">出卡范围：</span>
              <Button
                size="sm"
                variant="outline"
                aria-pressed={!scope.anchorId && !scope.pointId}
                className={cn(
                  !scope.anchorId && !scope.pointId &&
                    "bg-surface text-primary border-primary/50 shadow-xs font-medium",
                )}
                onClick={() => onScopeChange({})}
              >
                整份简历
              </Button>
              {(scope.anchorId || scope.pointId) && (
                <span className="text-xs text-dim">
                  已选：
                  {scope.pointId
                    ? index.anchors.flatMap((a) => a.points).find((p) => p.id === scope.pointId)?.name
                    : index.anchors.find((a) => a.id === scope.anchorId)?.title}
                </span>
              )}
            </div>

            <div className="space-y-3">
              {index.anchors.map((anchor) => {
                const isCollapsed = collapsed[anchor.id];
                const anchorSelected = scope.anchorId === anchor.id && !scope.pointId;
                const bound = anchor.points.filter((p) => p.bindings.length > 0).length;
                return (
                  <section key={anchor.id} className="rounded-md border border-border/70">
                    <div className="flex items-start gap-2 px-3 py-2">
                      <button
                        type="button"
                        className="mt-0.5 text-dim hover:text-text"
                        aria-label={isCollapsed ? "展开" : "收起"}
                        aria-expanded={!isCollapsed}
                        onClick={() => setCollapsed((prev) => ({ ...prev, [anchor.id]: !prev[anchor.id] }))}
                      >
                        {isCollapsed ? <ChevronRight size={15} /> : <ChevronDown size={15} />}
                      </button>
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <Badge variant="outline" className="text-[10px]">{KIND_LABEL[anchor.kind]}</Badge>
                          <span className="font-semibold break-words">{anchor.title}</span>
                          <span className="text-xs text-dim">{bound}/{anchor.points.length} 已绑定</span>
                        </div>
                        {anchor.evidence && (
                          <div className="mt-1 line-clamp-2 text-xs leading-5 text-dim">“{anchor.evidence}”</div>
                        )}
                      </div>
                      <Button
                        size="sm"
                        variant="outline"
                        aria-pressed={anchorSelected}
                        className={cn(
                          "shrink-0 h-8 px-2.5 text-xs",
                          anchorSelected &&
                            "bg-surface text-primary border-primary/50 shadow-xs font-medium",
                        )}
                        disabled={bound === 0}
                        onClick={() => onScopeChange({ anchorId: anchor.id })}
                      >
                        只练这条
                      </Button>
                    </div>
                    {!isCollapsed && (
                      <div className="space-y-1.5 border-t border-border/60 px-3 py-2">
                        {anchor.points.map((point) =>
                          point.bindings.length === 0 ? (
                            <GapRow
                              key={point.id}
                              point={point}
                              busy={busy}
                              onSupplement={() => onSupplement([point.id])}
                            />
                          ) : (
                            <PointRow
                              key={point.id}
                              point={point}
                              selected={scope.pointId === point.id}
                              onSelect={() => onScopeChange({ anchorId: anchor.id, pointId: point.id })}
                            />
                          ),
                        )}
                      </div>
                    )}
                  </section>
                );
              })}
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}
