import { useEffect, useMemo, useRef, useState } from "react";
import { ScoreHistoryEntry } from "../../types/api";

const WEEKS = 52;
const DAYS = 7;
const DAY_LABELS = ["", "一", "", "三", "", "五", ""];

/** Local YYYY-MM-DD. toISOString() is UTC — east of UTC it keys cells one day
 *  behind the server-provided local date strings in `history`. */
function localDateKey(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function getColor(count: number): string {
  if (count === 0) return "var(--border)";
  if (count === 1) return "color-mix(in srgb, var(--sig-accent) 38%, transparent)";
  if (count === 2) return "color-mix(in srgb, var(--sig-accent) 68%, transparent)";
  return "var(--sig-accent)";
}

interface CellData {
  date: string;
  count: number;
  avgScore: number | null;
}

interface LearningHeatmapProps {
  history: ScoreHistoryEntry[] | undefined;
}

export default function LearningHeatmap({ history }: LearningHeatmapProps) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [activeCell, setActiveCell] = useState<CellData | null>(null);
  const hasHistory = Boolean(history && history.length > 0);

  useEffect(() => {
    const el = scrollRef.current;
    if (el) {
      el.scrollLeft = el.scrollWidth;
    }
  }, [hasHistory]);

  const { grid, months } = useMemo(() => {
    const today = new Date();
    today.setHours(0, 0, 0, 0);

    const dayMap = new Map<string, { count: number; scoredCount: number; totalScore: number }>();
    (history || []).forEach((h) => {
      if (!h.date) return;
      const key = h.date.slice(0, 10);
      const existing = dayMap.get(key) || { count: 0, scoredCount: 0, totalScore: 0 };
      existing.count++;
      if (h.avg_score != null && Number.isFinite(Number(h.avg_score))) {
        existing.totalScore += Number(h.avg_score);
        existing.scoredCount++;
      }
      dayMap.set(key, existing);
    });

    const endDay = new Date(today);
    const endDow = endDay.getDay();
    const startDay = new Date(endDay);
    startDay.setDate(startDay.getDate() - (WEEKS * 7 - 1) - endDow);

    const cells: CellData[][] = [];
    const monthLabels: { label: string; col: number }[] = [];
    let lastMonth = -1;
    let lastLabelCol = -99;

    for (let w = 0; w < WEEKS; w++) {
      const week: CellData[] = [];
      for (let d = 0; d < DAYS; d++) {
        const current = new Date(startDay);
        current.setDate(startDay.getDate() + w * 7 + d);
        const key = localDateKey(current);
        const info = dayMap.get(key);
        const isFuture = current > today;
        week.push({
          date: key,
          count: isFuture ? -1 : (info?.count || 0),
          avgScore: info && info.scoredCount > 0 ? Math.round((info.totalScore / info.scoredCount) * 10) / 10 : null,
        });
        if (d === 0 && current.getMonth() !== lastMonth) {
          lastMonth = current.getMonth();
          if (w - lastLabelCol >= 3 && w <= WEEKS - 2) {
            monthLabels.push({
              label: `${current.getMonth() + 1}月`,
              col: w,
            });
            lastLabelCol = w;
          }
        }
      }
      cells.push(week);
    }

    return { grid: cells, months: monthLabels };
  }, [history]);

  if (!history || history.length === 0) return null;

  return (
    <div>
      <div ref={scrollRef} className="overflow-x-auto pb-1 sig-workspace-scroll">
        <div className="flex items-stretch gap-1.5 min-w-[660px] w-full">
          <div className="flex flex-col shrink-0 pt-6">
            <div className="flex-1 grid grid-rows-7 gap-[3px]">
              {DAY_LABELS.map((label, i) => (
                <div key={i} className="flex items-center justify-end text-[10px] text-dim leading-none pr-0.5 select-none">
                  {label}
                </div>
              ))}
            </div>
          </div>
          <div className="flex-1 min-w-0">
            <div
              className="grid gap-[3px] mb-2 h-4"
              style={{ gridTemplateColumns: `repeat(${WEEKS}, minmax(10px, 1fr))` }}
            >
              {grid.map((_, w) => {
                const m = months.find((item) => item.col === w);
                return (
                  <div key={w} className="relative h-4 overflow-visible">
                    {m && (
                      <span className="absolute left-0 top-0 text-[10px] leading-4 text-dim whitespace-nowrap select-none">
                        {m.label}
                      </span>
                    )}
                  </div>
                );
              })}
            </div>
            <div
              className="grid gap-[3px]"
              style={{ gridTemplateColumns: `repeat(${WEEKS}, minmax(10px, 1fr))` }}
            >
              {grid.map((week, w) => (
                <div key={w} className="grid grid-rows-7 gap-[3px]">
                  {week.map((cell, d) => {
                    const alignClass =
                      w < 4 ? "left-0" : w > WEEKS - 6 ? "right-0" : "left-1/2 -translate-x-1/2";
                    const verticalClass = d < 2 ? "top-full mt-1.5" : "bottom-full mb-1.5";
                    return (
                      <div
                        key={d}
                        onClick={() => cell.count >= 0 && setActiveCell(cell)}
                        className={`aspect-square w-full min-w-[10px] rounded-[2px] transition-colors group relative ${
                          cell.count >= 0 ? "cursor-pointer" : ""
                        } ${activeCell?.date === cell.date ? "ring-1 ring-primary" : ""}`}
                        style={{
                          backgroundColor: cell.count < 0 ? "transparent" : getColor(cell.count),
                          opacity: cell.count < 0 ? 0.2 : 1,
                        }}
                      >
                        {cell.count >= 0 && (
                          <div className={`pointer-events-none absolute ${verticalClass} ${alignClass} hidden group-hover:block z-50`}>
                            <div className="bg-card border border-border rounded-[6px] px-2.5 py-1.5 shadow-lg text-xs whitespace-nowrap">
                              <div className="font-medium font-mono">{cell.date}</div>
                              <div className="text-dim mt-0.5">
                                {cell.count > 0
                                  ? `${cell.count} 次训练${cell.avgScore != null ? ` · 均分 ${cell.avgScore}` : ""}`
                                  : "无训练"}
                              </div>
                            </div>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>
      <div className="flex items-center justify-between gap-2 mt-2 text-[10px] text-dim">
        <div className="min-w-0 truncate">
          {activeCell ? (
            <span>
              <span className="font-mono font-medium text-foreground">{activeCell.date}</span>
              {" · "}
              {activeCell.count > 0
                ? `${activeCell.count} 次训练${activeCell.avgScore != null ? ` · 均分 ${activeCell.avgScore}` : ""}`
                : "无训练"}
            </span>
          ) : (
            <span className="md:hidden">点击方格查看当日明细</span>
          )}
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
          <span>少</span>
          {[0, 1, 2, 3].map((level) => (
            <div
              key={level}
              className="w-[11px] h-[11px] rounded-[2px]"
              style={{ backgroundColor: getColor(level) }}
            />
          ))}
          <span>多</span>
        </div>
      </div>
    </div>
  );
}
