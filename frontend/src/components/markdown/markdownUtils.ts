import { containsEmoji, splitEmojiTokens } from "@/lib/emojiTokens";

export interface MdastNode {
  type: string;
  value?: string;
  children?: MdastNode[];
  [key: string]: unknown;
}

const FENCE_OPEN_RE = /^[ \t]*(`{3,}|~{3,})(.*)$/;
const FENCE_CLOSE_RE = /^[ \t]*(`{3,}|~{3,})[ \t]*$/;
const SINGLE_LINE_DISPLAY_MATH_RE = /^([ \t]*)\$\$(.+)\$\$[ \t]*$/;
const MATH_BLOCK_DOLLAR_LINE_RE = /^([ \t]*)(\$\$+)[ \t]*$/;
const MATH_BLOCK_DOLLAR_OPEN_WITH_BODY_RE = /^([ \t]*)(\$\$+)[ \t]*(\S[^$`\n]*)$/;
const MATH_BLOCK_DOLLAR_CLOSE_WITH_BODY_RE = /^([ \t]*)(.*\S)[ \t]*(\$\$+)[ \t]*$/;
const MATH_BLOCK_BRACKET_OPEN_RE = /^([ \t]*)\\\[[ \t]*$/;
const MATH_BLOCK_BRACKET_CLOSE_RE = /^([ \t]*)\\\][ \t]*$/;
const MATH_BLOCK_BRACKET_CLOSE_WITH_BODY_RE = /^([ \t]*)(.*\S)[ \t]*\\\][ \t]*$/;
const GFM_TABLE_LINE_RE = /^\s*\|.*\|\s*$/;
const BOX_DRAWING_RE = /[┌┐└┘├┤┬┴┼─│═║╔╗╚╝▼▲►◄]/g;
const BR_ONLY_RE = /^<br\s*\/?>$/i;
const SKIP_BREAK_NODE_TYPES = new Set(["code", "inlineCode", "math", "inlineMath"]);

function hasEvenBackslashesBefore(str: string, pos: number): boolean {
  let count = 0;
  let k = pos - 1;
  while (k >= 0 && str[k] === "\\") {
    count++;
    k--;
  }
  return count % 2 === 0;
}

function hasUnescapedCloseBracket(line: string): boolean {
  for (let i = 0; i < line.length - 1; i++) {
    if (line[i] === "\\" && line[i + 1] === "\\") {
      i++;
      continue;
    }
    if (line[i] === "\\" && line[i + 1] === "]") {
      return true;
    }
  }
  return false;
}

/**
 * Normalize `\(...\)` and `\[...\]` math delimiters to `$...$` and `$$...$$`,
 * expand standalone single-line `$$...$$` paragraphs into multi-line `$$\n...\n$$`
 * blocks, protect multi-line `$$...$$` blocks (including unclosed streaming blocks),
 * guard prose currency pairs (`$100 and $200`), and escape inner `|` inside inline
 * `$...$` on GFM table rows — all strictly outside fenced and inline code.
 */
export function normalizeMathDelimiters(source: string): string {
  if (!source || (!source.includes("$") && !source.includes("\\"))) {
    return source;
  }

  const lines = source.split(/\r?\n/);
  const out: string[] = [];
  let inFence = false;
  let fenceChar = "";
  let fenceLen = 0;

  let inMathBlock = false;
  let mathBlockCloser: "$$" | "\\]" = "$$";
  let mathOpenFence = "$$";
  let mathOpenIdx = -1;
  let mathOpenIndent = "";

  for (const line of lines) {
    if (inFence) {
      out.push(line);
      const closeMatch = line.match(FENCE_CLOSE_RE);
      if (closeMatch && closeMatch[1][0] === fenceChar && closeMatch[1].length >= fenceLen) {
        inFence = false;
      }
      continue;
    }

    if (inMathBlock) {
      if (mathBlockCloser === "$$") {
        const closeLineMatch = line.match(MATH_BLOCK_DOLLAR_LINE_RE);
        if (closeLineMatch && closeLineMatch[2].length >= mathOpenFence.length) {
          out.push(line);
          inMathBlock = false;
          continue;
        }
        const trailingClose = line.match(MATH_BLOCK_DOLLAR_CLOSE_WITH_BODY_RE);
        if (trailingClose && trailingClose[3].length >= mathOpenFence.length) {
          const closePos = line.lastIndexOf(trailingClose[3]);
          if (hasEvenBackslashesBefore(line, closePos)) {
            out.push(`${trailingClose[1]}${trailingClose[2]}`);
            out.push(`${trailingClose[1]}${trailingClose[3]}`);
            inMathBlock = false;
            continue;
          }
        }
      } else {
        const closeBracket = line.match(MATH_BLOCK_BRACKET_CLOSE_RE);
        if (closeBracket) {
          out.push(`${closeBracket[1]}$$`);
          inMathBlock = false;
          continue;
        }
        const trailingBracket = line.match(MATH_BLOCK_BRACKET_CLOSE_WITH_BODY_RE);
        if (trailingBracket) {
          const bracketIdx = line.lastIndexOf("]");
          if (!hasEvenBackslashesBefore(line, bracketIdx)) {
            out.push(`${trailingBracket[1]}${trailingBracket[2]}`);
            out.push(`${trailingBracket[1]}$$`);
            inMathBlock = false;
            continue;
          }
        }
      }
      out.push(line);
      continue;
    }

    const fenceMatch = line.match(FENCE_OPEN_RE);
    if (fenceMatch && (fenceMatch[1][0] === "~" || !fenceMatch[2].includes("`"))) {
      inFence = true;
      fenceChar = fenceMatch[1][0];
      fenceLen = fenceMatch[1].length;
      out.push(line);
      continue;
    }

    // Multi-line `$$` fence opener (standalone `$$` line)
    const dollarFenceMatch = line.match(MATH_BLOCK_DOLLAR_LINE_RE);
    if (dollarFenceMatch) {
      inMathBlock = true;
      mathBlockCloser = "$$";
      mathOpenIndent = dollarFenceMatch[1];
      mathOpenFence = dollarFenceMatch[2];
      out.push(line);
      mathOpenIdx = out.length - 1;
      continue;
    }

    // Multi-line `$$` opener with math starting on the same line (e.g. `$$\begin{bmatrix}`)
    const dollarInlineOpen = line.match(MATH_BLOCK_DOLLAR_OPEN_WITH_BODY_RE);
    if (dollarInlineOpen) {
      inMathBlock = true;
      mathBlockCloser = "$$";
      mathOpenIndent = dollarInlineOpen[1];
      mathOpenFence = dollarInlineOpen[2];
      out.push(`${mathOpenIndent}${mathOpenFence}`);
      mathOpenIdx = out.length - 1;
      out.push(`${mathOpenIndent}${dollarInlineOpen[3]}`);
      continue;
    }

    // Multi-line `\[` fence opener (standalone `\[` line)
    const bracketFenceMatch = line.match(MATH_BLOCK_BRACKET_OPEN_RE);
    if (bracketFenceMatch) {
      inMathBlock = true;
      mathBlockCloser = "\\]";
      mathOpenIndent = bracketFenceMatch[1];
      mathOpenFence = "$$";
      out.push(`${mathOpenIndent}$$`);
      mathOpenIdx = out.length - 1;
      continue;
    }

    // Multi-line `\[` opener with body on the first line and no closing `\]` on this line
    const bracketWithBody = line.match(/^([ \t]*)\\\[[ \t]*(\S.*)$/);
    if (bracketWithBody && !hasUnescapedCloseBracket(line)) {
      inMathBlock = true;
      mathBlockCloser = "\\]";
      mathOpenIndent = bracketWithBody[1];
      mathOpenFence = "$$";
      out.push(`${mathOpenIndent}$$`);
      mathOpenIdx = out.length - 1;
      out.push(`${mathOpenIndent}${bracketWithBody[2]}`);
      continue;
    }

    const isTableLine = GFM_TABLE_LINE_RE.test(line);
    const normalizedLine = normalizeLineOutsideCode(line, isTableLine);
    const displayMatch = normalizedLine.match(SINGLE_LINE_DISPLAY_MATH_RE);
    if (displayMatch && !displayMatch[2].includes("$$")) {
      const [, indent, body] = displayMatch;
      const trimmedBody = body.trim();
      if (trimmedBody) {
        out.push(`${indent}$$`);
        out.push(`${indent}${trimmedBody}`);
        out.push(`${indent}$$`);
        continue;
      }
    }
    out.push(normalizedLine);
  }

  // Guard unclosed display math at EOF (e.g. mid-stream SSE `$$\n\begin{bmatrix} 1 & 2`)
  // so rehype-katex does not flash a red ParseError before the closing `$$` arrives.
  if (inMathBlock && mathOpenIdx >= 0 && mathOpenIdx < out.length) {
    out[mathOpenIdx] = `${mathOpenIndent}${mathOpenFence.replace(/\$/g, "\\$")}`;
  }

  return out.join("\n");
}

interface LineSegment {
  code: boolean;
  text: string;
}

function splitInlineCodeSegments(line: string): LineSegment[] {
  const segments: LineSegment[] = [];
  let plainStart = 0;
  let i = 0;

  while (i < line.length) {
    if (line[i] === "\\" && i + 1 < line.length) {
      i += 2;
      continue;
    }
    if (line[i] === "`") {
      let ticks = 0;
      while (i + ticks < line.length && line[i + ticks] === "`") ticks++;

      // CommonMark §6.1: match a closing backtick string of the exact same length.
      let j = i + ticks;
      let closeEnd = -1;
      while (j < line.length) {
        if (line[j] === "`") {
          let run = 0;
          while (j + run < line.length && line[j + run] === "`") run++;
          if (run === ticks) {
            closeEnd = j + run;
            break;
          }
          j += run;
        } else {
          j++;
        }
      }

      if (closeEnd !== -1) {
        if (i > plainStart) {
          segments.push({ code: false, text: line.slice(plainStart, i) });
        }
        segments.push({ code: true, text: line.slice(i, closeEnd) });
        i = closeEnd;
        plainStart = closeEnd;
        continue;
      }

      // Unclosed backtick run: keep remainder untouched (also safe during SSE streaming).
      if (i > plainStart) {
        segments.push({ code: false, text: line.slice(plainStart, i) });
      }
      segments.push({ code: true, text: line.slice(i) });
      plainStart = line.length;
      break;
    }
    i++;
  }

  if (plainStart < line.length) {
    segments.push({ code: false, text: line.slice(plainStart) });
  }

  return segments;
}

function normalizeLineOutsideCode(line: string, isTableLine = false): string {
  const segments = splitInlineCodeSegments(line);
  return segments
    .map((seg) => {
      if (seg.code) return seg.text;
      let next = normalizeLatexDelimitersInPlainText(seg.text);
      next = guardCurrencyPairs(next);
      if (isTableLine && next.includes("$") && next.includes("|")) {
        next = rewriteTableMathPipes(next);
      }
      return next;
    })
    .join("");
}

function normalizeLatexDelimitersInPlainText(text: string): string {
  let result = "";
  let i = 0;
  while (i < text.length) {
    if (text[i] === "\\" && i + 1 < text.length) {
      const next = text[i + 1];
      // Consume escaped backslash pairs `\\` atomically before checking `\[`, `\]`, `\(`, `\)`
      // so LaTeX row breaks `\\[4pt]` / `\\(x + y)` and paths `C:\\[dir]` stay intact.
      if (next === "\\") {
        result += "\\\\";
        i += 2;
        continue;
      }
      if (next === "[" || next === "]") {
        result += "$$";
        i += 2;
        continue;
      }
      if (next === "(" || next === ")") {
        result += "$";
        i += 2;
        continue;
      }
      result += "\\" + next;
      i += 2;
      continue;
    }
    result += text[i];
    i++;
  }
  return result;
}

function guardCurrencyPairs(text: string): string {
  if (!text.includes("$")) return text;
  return text.replace(
    /\$(\d+(?:[.,]\d+)?(?:[kKmMbB])?(?:\s+[A-Za-z\u4e00-\u9fff][^$\\`\n]*?|\s*[-–—~]\s*))\$(?=\d)/g,
    (match, inner: string, offset: number, str: string) => {
      if (offset > 0 && (str[offset - 1] === "$" || !hasEvenBackslashesBefore(str, offset))) {
        return match;
      }
      return `\\$${inner}\\$`;
    },
  );
}

function rewriteTableMathPipes(text: string): string {
  let out = "";
  let i = 0;
  while (i < text.length) {
    if (text[i] === "\\" && i + 1 < text.length) {
      out += text.slice(i, i + 2);
      i += 2;
      continue;
    }
    if (text[i] === "$") {
      let openLen = 0;
      while (i + openLen < text.length && text[i + openLen] === "$") openLen++;
      if (openLen > 2) {
        out += text.slice(i, i + openLen);
        i += openLen;
        continue;
      }

      let j = i + openLen;
      let closePos = -1;
      while (j < text.length) {
        if (text[j] === "\\" && j + 1 < text.length) {
          j += 2;
          continue;
        }
        if (text[j] === "$") {
          let run = 0;
          while (j + run < text.length && text[j + run] === "$") run++;
          if (run === openLen) {
            closePos = j;
            break;
          }
          j += run;
          continue;
        }
        j++;
      }

      // Skip unclosed `$` or cross-cell currency like `| $100 | $200 |`
      if (
        closePos === -1 ||
        (openLen === 1 && closePos + 1 < text.length && /\d/.test(text[closePos + 1]))
      ) {
        out += text.slice(i, i + openLen);
        i += openLen;
        continue;
      }

      const delim = "$".repeat(openLen);
      const inner = text.slice(i + openLen, closePos);
      let rewritten = "";
      let k = 0;
      while (k < inner.length) {
        if (inner[k] === "\\" && k + 1 < inner.length) {
          rewritten += inner.slice(k, k + 2);
          k += 2;
          continue;
        }
        if (inner[k] === "|") {
          rewritten += "\\vert ";
          k += 1;
          continue;
        }
        rewritten += inner[k];
        k += 1;
      }

      out += `${delim}${rewritten}${delim}`;
      i = closePos + openLen;
      continue;
    }
    out += text[i];
    i++;
  }
  return out;
}

/**
 * Lightweight remark plugin that turns `<br>` / `<br/>` HTML nodes (especially inside
 * GFM table cells) into MDAST `break` nodes without enabling arbitrary raw HTML or
 * touching escaped `\<br>` / `&lt;br&gt;` text nodes.
 */
export function remarkTableBreaks() {
  return (tree: MdastNode) => {
    transformNode(tree);
  };
}

function transformNode(node: MdastNode): void {
  if (SKIP_BREAK_NODE_TYPES.has(node.type) || !Array.isArray(node.children)) return;
  const nextChildren: MdastNode[] = [];

  for (const child of node.children) {
    if (child.type === "html" && typeof child.value === "string" && BR_ONLY_RE.test(child.value.trim())) {
      nextChildren.push({ type: "break" });
      continue;
    }
    if (!SKIP_BREAK_NODE_TYPES.has(child.type)) {
      transformNode(child);
    }
    nextChildren.push(child);
  }

  node.children = nextChildren;
}

/**
 * Remark plugin that replaces raw Unicode emoji sequences inside prose/headings/tables
 * (skipping code blocks, inline code, and math) with custom HAST `span[data-emoji-glyph]`
 * nodes rendered by `<VectorEmoji />` so OS color-bitmap emojis never appear.
 */
export function remarkEmojiToVector() {
  return (tree: MdastNode) => {
    transformEmojiNodes(tree);
  };
}

function transformEmojiNodes(node: MdastNode): void {
  if (SKIP_BREAK_NODE_TYPES.has(node.type) || node.type === "html" || !Array.isArray(node.children)) {
    return;
  }
  const nextChildren: MdastNode[] = [];

  for (const child of node.children) {
    if (child.type === "text" && typeof child.value === "string" && containsEmoji(child.value)) {
      for (const seg of splitEmojiTokens(child.value)) {
        if (seg.emoji) {
          nextChildren.push({
            type: "emojiVector",
            data: {
              hName: "span",
              hProperties: { "data-emoji-glyph": seg.value },
            },
          });
        } else if (seg.value) {
          nextChildren.push({ type: "text", value: seg.value });
        }
      }
      continue;
    }
    if (!SKIP_BREAK_NODE_TYPES.has(child.type) && child.type !== "html") {
      transformEmojiNodes(child);
    }
    nextChildren.push(child);
  }

  node.children = nextChildren;
}

/**
 * Detect `ascii` / `diagram` or plain / `text` fenced blocks that represent ASCII
 * box-drawing or coordinate-axis diagrams so they render with crisp monospace diagram
 * layout rather than syntax-highlighted code.
 */
export function isAsciiDiagram(lang: string, code: string): boolean {
  const normalizedLang = lang.trim().toLowerCase();
  if (normalizedLang === "ascii" || normalizedLang === "diagram") {
    return true;
  }
  if (normalizedLang !== "" && normalizedLang !== "text" && normalizedLang !== "txt") {
    return false;
  }
  const boxMatches = code.match(BOX_DRAWING_RE);
  if (boxMatches && boxMatches.length >= 2) {
    return true;
  }
  // Also catch classic ASCII axis / flow diagrams (e.g. +------+---> with |)
  if (/^\s*\|/m.test(code) && /\+[-+]{3,}/.test(code) && /-->|->/.test(code)) {
    return true;
  }
  return false;
}
