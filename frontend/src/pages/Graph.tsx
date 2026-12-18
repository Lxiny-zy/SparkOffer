import { useState, useEffect, useRef, useCallback } from "react";
import { useNavigate } from "react-router-dom";
import { RefreshCw, ArrowRight, AlertTriangle, X } from "lucide-react";
import ForceGraph2D from "react-force-graph-2d";
import { getTopics, getGraphData } from "../api/interview";
import { getTopicIcon } from "../utils/topicIcons";
import { getScoreBand } from "@/lib/badge-presets";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import type { TopicInfo } from "../types/api";

const SIMILARITY_THRESHOLD = 0.65;

// Single source of truth for DOM score colors (theme-aware sig tokens).
function scoreToColor(score: number): string {
  return getScoreBand(score).color;
}

interface GraphPalette {
  success: string;
  accent: string;
  warning: string;
  danger: string;
  fg: string;
  line2: string;
}

function readGraphPalette(): GraphPalette {
  const isDark = typeof document !== "undefined" && document.documentElement.classList.contains("dark");
  const defaults: GraphPalette = isDark
    ? {
        success: "#6BBF6E",
        accent: "#8B6CFF",
        warning: "#E0A030",
        danger: "#FF6B5E",
        fg: "#F4F4F2",
        line2: "rgba(255, 255, 255, 0.22)",
      }
    : {
        success: "#2E7D32",
        accent: "#6D3BFF",
        warning: "#B26A00",
        danger: "#C8362B",
        fg: "#0B0B0D",
        line2: "rgba(11, 11, 13, 0.22)",
      };
  if (typeof window === "undefined") return defaults;
  const cs = getComputedStyle(document.documentElement);
  const pick = (token: string, fallback: string) => cs.getPropertyValue(token).trim() || fallback;
  return {
    success: pick("--sig-success", defaults.success),
    accent: pick("--sig-accent", defaults.accent),
    warning: pick("--sig-warning", defaults.warning),
    danger: pick("--sig-danger", defaults.danger),
    fg: pick("--sig-fg", defaults.fg),
    line2: pick("--sig-line-2", defaults.line2),
  };
}

function scoreToCanvasColor(score: number | null | undefined, palette: GraphPalette): string {
  if (score == null || !Number.isFinite(score)) return palette.line2;
  if (score >= 8) return palette.success;
  if (score >= 6) return palette.accent;
  if (score >= 4) return palette.warning;
  return palette.danger;
}

export default function Graph() {
  const navigate = useNavigate();
  const [topics, setTopics] = useState<Record<string, TopicInfo>>({});
  const [topicsError, setTopicsError] = useState<string | null>(null);
  const [selectedTopic, setSelectedTopic] = useState<string | null>(null);
  const [graphData, setGraphData] = useState<any>(null);
  const [graphError, setGraphError] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [hoveredNode, setHoveredNode] = useState<any>(null);
  // Touch devices have no hover: first tap pins the detail card, second tap
  // (on the same node) navigates to the review page.
  const [tappedNode, setTappedNode] = useState<any>(null);
  const hoveredNodeRef = useRef<any>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const fgRef = useRef<any>(null);
  const paletteRef = useRef<GraphPalette>(readGraphPalette());
  const reducedMotionRef = useRef<boolean>(
    typeof window !== "undefined" && Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches),
  );
  const loadGenerationRef = useRef(0);
  const zoomTimerRef = useRef<number | null>(null);
  const clampTimerRef = useRef<number | null>(null);
  const [dimensions, setDimensions] = useState<{ width: number; height: number }>({ width: 800, height: 500 });

  const repaintCanvas = useCallback(() => {
    fgRef.current?.refresh?.();
    const z = fgRef.current?.zoom?.();
    if (typeof z === "number" && Number.isFinite(z)) {
      fgRef.current.zoom(z, 0);
    }
  }, []);

  useEffect(() => {
    paletteRef.current = readGraphPalette();
    const observer = new MutationObserver(() => {
      paletteRef.current = readGraphPalette();
      repaintCanvas();
    });
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });

    const mq = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    const onMotionChange = () => {
      if (mq) reducedMotionRef.current = mq.matches;
    };
    mq?.addEventListener("change", onMotionChange);

    return () => {
      observer.disconnect();
      mq?.removeEventListener("change", onMotionChange);
    };
  }, [repaintCanvas]);

  const loadTopics = useCallback(() => {
    setTopicsError(null);
    getTopics()
      .then((data) => {
        setTopics(data);
        setTopicsError(null);
      })
      .catch((err: unknown) => {
        setTopicsError(err instanceof Error && err.message ? err.message : "加载知识领域失败");
      });
  }, []);

  useEffect(() => {
    loadTopics();
  }, [loadTopics]);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const ro = new ResizeObserver((entries: ResizeObserverEntry[]) => {
      const { width } = entries[0].contentRect;
      const height =
        width < 500
          ? Math.max(300, Math.min(Math.round(width * 0.82), 360))
          : Math.max(280, Math.min(width * 0.65, 600));
      setDimensions({ width, height });
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const handleSelectTopic = useCallback(async (key: string) => {
    const generation = ++loadGenerationRef.current;
    setSelectedTopic(key);
    setGraphData(null);
    setGraphError(null);
    setTappedNode(null);
    setLoading(true);
    try {
      const data = await getGraphData(key);
      if (generation !== loadGenerationRef.current) return;
      setGraphData(data);
      if (zoomTimerRef.current) window.clearTimeout(zoomTimerRef.current);
      if (clampTimerRef.current) window.clearTimeout(clampTimerRef.current);
      zoomTimerRef.current = window.setTimeout(() => {
        const duration = reducedMotionRef.current ? 0 : 400;
        fgRef.current?.zoomToFit(duration, 48);
        const clampZoom = () => {
          const z = fgRef.current?.zoom?.();
          if (typeof z === "number" && Number.isFinite(z) && z > 2.2) {
            fgRef.current.zoom(2.2, 0);
          }
        };
        if (duration === 0) {
          clampZoom();
        } else {
          clampTimerRef.current = window.setTimeout(clampZoom, duration + 30);
        }
      }, 300);
    } catch (err: unknown) {
      if (generation !== loadGenerationRef.current) return;
      setGraphData(null);
      setGraphError(err instanceof Error && err.message ? err.message : "能力星图加载失败");
    } finally {
      if (generation === loadGenerationRef.current) setLoading(false);
    }
  }, []);

  // Cancel a pending zoomToFit on unmount — firing it on a dead canvas is a noop
  // at best and a console error at worst.
  useEffect(() => () => {
    if (zoomTimerRef.current) window.clearTimeout(zoomTimerRef.current);
    if (clampTimerRef.current) window.clearTimeout(clampTimerRef.current);
  }, []);

  // Auto-refresh when user returns (e.g. after training).
  useEffect(() => {
    const handleVisibilityChange = () => {
      if (document.visibilityState === "visible" && selectedTopic) {
        handleSelectTopic(selectedTopic);
      }
    };
    document.addEventListener("visibilitychange", handleVisibilityChange);
    return () => document.removeEventListener("visibilitychange", handleVisibilityChange);
  }, [selectedTopic, handleSelectTopic]);

  // Read hover from a ref so this callback stays referentially stable (deps []).
  // A [hoveredNode] dep rebuilt it on every hover, changing the nodeCanvasObject
  // prop and forcing ForceGraph2D to re-process the whole graph. handleNodeHover
  // calls fgRef.refresh() to repaint the highlight without a prop change.
  const paintNode = useCallback((node: any, ctx: CanvasRenderingContext2D, globalScale: number = 1) => {
    const isHovered = hoveredNodeRef.current === node;
    const r = 5 + (node.difficulty || 3) * 1.2;
    const palette = paletteRef.current;
    const color = scoreToCanvasColor(node.score, palette);
    const textColor = palette.fg;

    if (isHovered) {
      ctx.shadowColor = color;
      ctx.shadowBlur = 16;
    }

    ctx.beginPath();
    ctx.arc(node.x, node.y, r, 0, 2 * Math.PI);
    ctx.fillStyle = color;
    ctx.fill();
    ctx.shadowBlur = 0;

    if (isHovered) {
      ctx.strokeStyle = textColor;
      ctx.lineWidth = 1.5 / Math.max(globalScale, 0.75);
      ctx.stroke();
    }

    const rawLabel = String(node.focus_area || node.question || "").trim();
    const label = rawLabel.length > 18 ? `${rawLabel.slice(0, 18)}…` : rawLabel;
    const baseSize = isHovered ? 12.5 : 11.5;
    const fontSize = Math.min(13, Math.max(9.5, baseSize / Math.max(globalScale, 0.6)));
    ctx.font = `${isHovered ? 600 : 500} ${fontSize}px Inter, "Noto Sans SC", sans-serif`;
    ctx.textAlign = "center";
    ctx.fillStyle = textColor;
    ctx.globalAlpha = isHovered ? 1 : 0.78;
    ctx.fillText(label, node.x, node.y - r - 5 / Math.max(globalScale, 0.75));
    ctx.globalAlpha = 1;
  }, []);

  const handleNodeHover = useCallback((node: any) => {
    hoveredNodeRef.current = node;
    setHoveredNode(node);          // drives the tooltip overlay
    repaintCanvas();               // repaint canvas highlight without a prop change
  }, [repaintCanvas]);

  // The canvas is intentionally a visual enhancement. Keep the same selected
  // node state available to the keyboard-friendly list below the graph.
  const selectNode = useCallback((node: any) => {
    setTappedNode(node);
    setHoveredNode(null);
    hoveredNodeRef.current = node;
    repaintCanvas();
  }, [repaintCanvas]);

  const paintLink = useCallback((link: any, ctx: CanvasRenderingContext2D) => {
    const sim = Number.isFinite(link.similarity) ? link.similarity : SIMILARITY_THRESHOLD;
    const weight = Math.min(1, Math.max(0.35, (sim - SIMILARITY_THRESHOLD) * 2.5 + 0.35));
    ctx.save();
    ctx.globalAlpha = weight;
    ctx.strokeStyle = paletteRef.current.line2;
    ctx.lineWidth = 0.5 + sim * 1.5;
    ctx.beginPath();
    ctx.moveTo(link.source.x, link.source.y);
    ctx.lineTo(link.target.x, link.target.y);
    ctx.stroke();
    ctx.restore();
  }, []);

  const topicEntries = Object.entries(topics);

  return (
    <div className="sig-page flex-1 overflow-y-auto min-h-0 px-4 py-5 pb-24 md:px-6 md:py-10 max-w-4xl mx-auto w-full">
      <div className="mb-6 animate-fade-in">
        <div className="sig-kicker mb-2">// 能力星图 / KNOWLEDGE GRAPH</div>
        <h1 className="sig-display text-2xl md:text-[28px]">能力星图<span className="sig-accent-c">.</span></h1>
      </div>

      {topicsError && (
        <div
          role="alert"
          className="mb-4 flex items-start justify-between gap-3 rounded-md border border-border px-3.5 py-2.5 text-xs"
          style={{
            color: "var(--sig-danger)",
            background: "color-mix(in srgb, var(--sig-danger) 8%, transparent)",
          }}
        >
          <div className="flex items-start gap-2 min-w-0">
            <AlertTriangle size={14} className="shrink-0 mt-0.5" />
            <span className="break-words">加载知识领域失败：{topicsError}</span>
          </div>
          <Button variant="outline" size="sm" className="h-7 gap-1.5 shrink-0" onClick={loadTopics}>
            <RefreshCw size={12} /> 重试
          </Button>
        </div>
      )}

      <div className="flex flex-nowrap md:flex-wrap overflow-x-auto md:overflow-visible gap-2 pb-1.5 mb-4 md:mb-6 -mx-4 px-4 md:mx-0 md:px-0 sig-workspace-scroll animate-fade-in-up items-center">
        {topicEntries.map(([key, info]) => {
          const isDisabled = info.enabled === false;
          const isResumeGap = key === "resume_gaps";
          const displayName = info.name || (isResumeGap ? "简历补充知识" : key);
          return (
            <Button
              key={key}
              variant={selectedTopic === key ? "secondary" : "ghost"}
              size="sm"
              className={cn("shrink-0", isDisabled && selectedTopic !== key && "opacity-70")}
              style={selectedTopic === key ? { borderColor: "var(--sig-accent)", borderWidth: 1, borderStyle: "solid" } : undefined}
              onClick={() => handleSelectTopic(key)}
            >
              <span className="inline-flex align-middle mr-1">{getTopicIcon(info.icon, 14)}</span>
              <span>{displayName}</span>
              {isResumeGap && (
                <span className="ml-1 px-1 py-0.5 rounded-[3px] text-[10px] leading-none border border-primary/35 text-primary bg-primary/8">
                  补全
                </span>
              )}
              {isDisabled && (
                <span className="ml-1 px-1 py-0.5 rounded-[3px] text-[10px] leading-none border border-border text-dim">
                  已停用
                </span>
              )}
            </Button>
          );
        })}
        {selectedTopic && !loading && (
          <Button variant="ghost" size="sm" onClick={() => handleSelectTopic(selectedTopic)} className="shrink-0">
            <RefreshCw size={14} /> 刷新
          </Button>
        )}
      </div>

      <Card ref={containerRef} className="relative animate-fade-in-up [animation-delay:0.1s]" style={{ minHeight: 280 }}>
        <CardContent className="p-0">
          {!selectedTopic && (
            <div className="flex items-center justify-center h-[280px] text-dim text-sm">
              选择一个领域查看题目关联图谱
            </div>
          )}

          {loading && (
            <div className="flex items-center justify-center h-[280px] text-dim text-sm gap-2">
              <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot" />
              <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot [animation-delay:0.2s]" />
              正在构建图谱...
            </div>
          )}

          {selectedTopic && !loading && graphError && (
            <div role="alert" className="flex flex-col items-center justify-center h-[280px] text-sm gap-3 px-4 text-center">
              <div className="flex items-center gap-2 font-medium" style={{ color: "var(--sig-danger)" }}>
                <AlertTriangle size={16} />
                <span>能力星图加载失败</span>
              </div>
              <p className="text-xs text-dim max-w-md break-words">{graphError}</p>
              <Button variant="outline" size="sm" className="gap-1.5" onClick={() => void handleSelectTopic(selectedTopic)}>
                <RefreshCw size={13} /> 重试
              </Button>
            </div>
          )}

          {selectedTopic && !loading && !graphError && graphData && graphData.nodes.length === 0 && (
            <div className="flex flex-col items-center justify-center h-[280px] text-dim text-sm gap-2 px-4 text-center">
              <div>该领域暂无已评分的训练记录</div>
              {graphData.meta && (
                <div className="text-[12px] text-dim/80 leading-relaxed mt-1">
                  {graphData.meta.sessions_total > 0 ? (
                    <>
                      共找到 <span className="text-text font-mono">{graphData.meta.sessions_total}</span> 条训练记录，其中
                      <span className="text-text font-mono"> {graphData.meta.sessions_with_scores}</span> 条已评分。
                      {graphData.meta.sessions_without_review > 0 && (
                        <span className="text-warning"> · {graphData.meta.sessions_without_review} 条评分未完成（流式被中断？）</span>
                      )}
                      {graphData.meta.sessions_total > 0 && graphData.meta.sessions_with_scores === 0 && (
                        <div className="mt-1 text-warning/80">
                          所有记录都缺少 scores —— 提交答案后请等评估完成再离开页面。
                        </div>
                      )}
                    </>
                  ) : (
                    <>未在该领域下找到任何训练记录，请确认 topic key 与训练时一致。</>
                  )}
                </div>
              )}
            </div>
          )}

          {selectedTopic && !loading && graphData && graphData.nodes.length > 0 && (
            <div aria-hidden="true">
            <ForceGraph2D
              ref={fgRef}
              graphData={graphData}
              width={dimensions.width}
              height={dimensions.height}
              minZoom={0.35}
              maxZoom={2.4}
              backgroundColor="transparent"
              nodeCanvasObject={paintNode}
              nodePointerAreaPaint={(node: any, color: string, ctx: CanvasRenderingContext2D) => {
                const r = 5 + (node.difficulty || 3) * 1.2;
                ctx.beginPath();
                ctx.arc(node.x, node.y, r + 4, 0, 2 * Math.PI);
                ctx.fillStyle = color;
                ctx.fill();
              }}
              linkCanvasObject={paintLink}
              onNodeHover={handleNodeHover}
              onNodeClick={(node: any) => {
                if (!node) return;
                const isTouch = window.matchMedia?.("(hover: none)").matches;
                if (isTouch && tappedNode !== node) {
                  // First tap on touch: pin the detail card instead of navigating.
                  selectNode(node);
                  return;
                }
                if (node.session_id) navigate(`/review/${node.session_id}`);
              }}
              cooldownTicks={80}
              d3AlphaDecay={0.03}
              d3VelocityDecay={0.3}
            />
            </div>
          )}

          {(() => {
            const activeNode = hoveredNode || tappedNode;
            if (!activeNode) return null;
            return (
              <div
                role="region"
                aria-live="polite"
                aria-label="当前节点详情"
                className="static w-full border-t border-border px-3.5 py-3 bg-card pointer-events-auto md:absolute md:top-3 md:right-3 md:w-auto md:max-w-[280px] md:rounded-[6px] md:border md:px-4 md:shadow-lg md:pointer-events-none animate-fade-in z-10 text-sm"
              >
                <h2 className="sr-only">当前节点详情</h2>
                <div className="flex items-start justify-between gap-2 mb-2">
                  <div className="font-medium text-text leading-snug flex-1 min-w-0">{activeNode.question}</div>
                  <button
                    type="button"
                    onClick={() => selectNode(null)}
                    aria-label="关闭节点详情"
                    className="md:hidden shrink-0 -mr-1 -mt-0.5 p-1 rounded text-dim hover:text-text hover:bg-secondary cursor-pointer"
                  >
                    <X size={15} />
                  </button>
                </div>
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] text-dim">
                  <span style={{ color: scoreToColor(activeNode.score) }}>{activeNode.score}/10</span>
                  {activeNode.focus_area && <span>{activeNode.focus_area}</span>}
                  {activeNode.date && <span>{activeNode.date}</span>}
                </div>
                {activeNode.session_id && (
                  <>
                    <div className="hidden md:flex mt-1.5 text-[11px] text-primary items-center gap-1">
                      {tappedNode === activeNode ? "再次点击打开本题回顾" : "点击查看本题回顾"} <ArrowRight size={11} aria-hidden="true" />
                    </div>
                    <Button
                      size="sm"
                      variant="outline"
                      className="mt-2.5 w-full justify-between md:hidden"
                      onClick={() => navigate(`/review/${activeNode.session_id}`)}
                    >
                      打开本题回顾 <ArrowRight size={13} />
                    </Button>
                  </>
                )}
              </div>
            );
          })()}
        </CardContent>
      </Card>

      {selectedTopic && graphData && graphData.nodes.length > 0 && (
        <details className="mt-4 border border-border rounded-[6px] overflow-hidden animate-fade-in">
          <summary className="cursor-pointer px-4 py-3 text-sm font-medium hover:bg-[color-mix(in_srgb,var(--sig-fg)_4%,transparent)]">
            题目列表
            <span className="ml-2 text-xs text-dim font-normal">{graphData.nodes.length} 题，可用键盘选择</span>
          </summary>
          <ul className="border-t border-border divide-y divide-border" aria-label="能力图谱题目列表">
            {graphData.nodes.map((node: any, index: number) => {
              const activeNode = hoveredNode || tappedNode;
              const isSelected = activeNode === node;
              return (
                <li key={node.id ?? node.session_id ?? index} className="flex items-center gap-2 px-3 py-2.5">
                  <button
                    type="button"
                    className="min-w-0 flex-1 text-left rounded px-2 py-1.5 hover:bg-[color-mix(in_srgb,var(--sig-fg)_4%,transparent)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                    onClick={() => selectNode(node)}
                    aria-pressed={isSelected}
                    aria-label={`选择题目：${node.question}`}
                  >
                    <span className="block truncate text-xs font-medium">{node.question}</span>
                    <span className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[11px] text-dim">
                      <span style={{ color: scoreToColor(node.score) }}>得分 {node.score}/10</span>
                      {node.focus_area && <span>{node.focus_area}</span>}
                      {node.date && <span>{node.date}</span>}
                    </span>
                  </button>
                  {node.session_id && (
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="shrink-0 text-xs"
                      onClick={() => navigate(`/review/${node.session_id}`)}
                      aria-label={`查看题目“${node.question}”的回顾`}
                    >
                      查看回顾 <ArrowRight size={13} aria-hidden="true" />
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
        </details>
      )}

      {selectedTopic && graphData && graphData.nodes.length > 0 && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 md:gap-5 mt-4 text-[13px] text-dim animate-fade-in">
          {[
            { score: 9, label: "8+" },
            { score: 7, label: "6-8" },
            { score: 5, label: "4-6" },
            { score: 2, label: "<4" },
          ].map((item) => (
            <div key={item.label} className="flex items-center gap-1.5">
              <span className="w-2.5 h-2.5 rounded-full inline-block" style={{ background: scoreToColor(item.score) }} />
              <span>{item.label}</span>
            </div>
          ))}
          <span className="ml-auto">共 {graphData.nodes.length} 题</span>
        </div>
      )}
    </div>
  );
}
