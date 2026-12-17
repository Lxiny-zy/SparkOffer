import type { KnowledgeTrainingCard } from "@/api/knowledgeTraining";
import { resolveDepthMeta } from "./depthMeta";
import { familiarityLabel } from "./sm2Preview";

export interface MarkdownExportOptions {
  scopeLabel: string;
  resolveTopicName?: (topic: string) => string;
}

function formatIsoDate(date = new Date()): string {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

export function exportCardsToMarkdown(
  cards: KnowledgeTrainingCard[],
  options: MarkdownExportOptions,
): string {
  const exportedAt = formatIsoDate();
  const lines: string[] = [
    `# SparkOffer 知识训练笔记 · ${options.scopeLabel}`,
    "",
    `- 导出日期：${exportedAt}`,
    `- 卡片数量：${cards.length} 张`,
    "",
    "---",
    "",
  ];

  cards.forEach((card, idx) => {
    const meta = resolveDepthMeta(card.depth);
    const topicName = options.resolveTopicName ? options.resolveTopicName(card.topic) : card.topic;
    const depthTag = meta.label || "通用";
    const fam = familiarityLabel(card.familiarity);
    const refs = (card.source_refs || [])
      .map((r) => (r.header_path ? `${r.filename} / ${r.header_path}` : r.filename))
      .filter(Boolean);

    lines.push(`## ${idx + 1}. ${card.title}`);
    lines.push("");
    const badges = [`深度：\`${depthTag}\``, `状态：\`${fam}\``];
    if (topicName) badges.push(`领域：\`${topicName}\``);
    if (card.tags?.length) badges.push(`标签：${card.tags.map((t) => `\`${t}\``).join(" ")}`);
    lines.push(`> ${badges.join(" · ")}`);
    if (card.resume_link) {
      lines.push(`> 简历关联：${card.resume_link.anchor_title} → ${card.resume_link.point_name}`);
    }
    if (refs.length > 0) {
      lines.push(`> 来源：${refs.join("；")}`);
    }
    lines.push("");

    lines.push(`### ${meta.questionHeading}`);
    lines.push("");
    lines.push(card.question.trim());
    lines.push("");

    if (card.mnemonic?.trim()) {
      lines.push(`**记忆口诀**：${card.mnemonic.trim()}`);
      lines.push("");
    }

    const knowledgeBlock = [
      `### ${meta.knowledgeHeading}`,
      "",
      card.knowledge.trim(),
      "",
    ];
    const exampleBlock = [
      `### ${meta.exampleHeading}`,
      "",
      card.example.trim(),
      "",
    ];
    if (meta.exampleFirst) {
      lines.push(...exampleBlock, ...knowledgeBlock);
    } else {
      lines.push(...knowledgeBlock, ...exampleBlock);
    }

    lines.push(`### ${meta.answerHeading}`);
    lines.push("");
    lines.push(card.answer.trim());
    lines.push("");

    const followUps = card.follow_ups || [];
    if (followUps.length > 0) {
      lines.push("### 追问记忆笔记");
      lines.push("");
      followUps.forEach((fu, fuIdx) => {
        lines.push(`**Q${fuIdx + 1}：${fu.question.trim()}**`);
        lines.push("");
        lines.push(fu.answer.trim());
        lines.push("");
      });
    }

    lines.push("---");
    lines.push("");
  });

  return lines.join("\n").trimEnd() + "\n";
}

function escapeTsvField(value: string): string {
  const normalized = value.replace(/\r\n?/g, "\n").replace(/\t/g, "  ").trim();
  if (normalized.includes('"') || normalized.includes("\n")) {
    return `"${normalized.replace(/"/g, '""')}"`;
  }
  return normalized;
}

function sanitizeAnkiTag(raw: string): string {
  return raw
    .trim()
    .replace(/\s+/g, "-")
    .replace(/[^\p{L}\p{N}_:/-]/gu, "");
}

/**
 * Generates an Anki 2.1.54+ compatible UTF-8 TSV file with metadata headers.
 * Uses ``#html:false`` with RFC 4180 quoting so Markdown, code snippets, and
 * KaTeX ``$...$`` / ``<T>`` syntax stay intact on import.
 */
export function exportCardsToAnkiTsv(cards: KnowledgeTrainingCard[]): string {
  const rows: string[] = [
    "#separator:tab",
    "#html:false",
    "#columns:Front\tBack\tTags",
    "#tags column:3",
  ];

  for (const card of cards) {
    const meta = resolveDepthMeta(card.depth);
    const frontParts = [
      meta.label ? `[${meta.label}] ${card.title}` : card.title,
      "",
      card.question.trim(),
    ];
    if (card.resume_link) {
      frontParts.push("", `(简历锚点: ${card.resume_link.anchor_title} -> ${card.resume_link.point_name})`);
    }

    const backParts: string[] = [card.answer.trim()];
    if (card.mnemonic?.trim()) {
      backParts.push("", `记忆口诀：${card.mnemonic.trim()}`);
    }
    if (meta.exampleFirst) {
      backParts.push("", `【${meta.exampleHeading}】\n${card.example.trim()}`);
      backParts.push("", `【${meta.knowledgeHeading}】\n${card.knowledge.trim()}`);
    } else {
      backParts.push("", `【${meta.knowledgeHeading}】\n${card.knowledge.trim()}`);
      backParts.push("", `【${meta.exampleHeading}】\n${card.example.trim()}`);
    }
    const followUps = card.follow_ups || [];
    if (followUps.length > 0) {
      backParts.push(
        "",
        "【追问记忆笔记】",
        ...followUps.map((fu) => `Q: ${fu.question.trim()}\nA: ${fu.answer.trim()}`),
      );
    }

    const tagSet = new Set<string>(["sparkoffer"]);
    if (card.depth) tagSet.add(sanitizeAnkiTag(`depth::${card.depth}`));
    if (card.topic) tagSet.add(sanitizeAnkiTag(`topic::${card.topic}`));
    for (const tag of card.tags || []) {
      const clean = sanitizeAnkiTag(tag);
      if (clean) tagSet.add(clean);
    }

    rows.push(
      [
        escapeTsvField(frontParts.join("\n")),
        escapeTsvField(backParts.join("\n")),
        escapeTsvField(Array.from(tagSet).join(" ")),
      ].join("\t"),
    );
  }

  return rows.join("\n") + "\n";
}

export function buildExportFilename(scopeSlug: string, ext: "md" | "tsv"): string {
  const safeSlug = scopeSlug
    .trim()
    .replace(/[\\/:*?"<>|\s]+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-|-$/g, "") || "cards";
  return `sparkoffer-${safeSlug}-${formatIsoDate()}.${ext}`;
}

export function triggerTextDownload(filename: string, content: string, mime: string): void {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
