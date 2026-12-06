/**
 * Pure Unicode emoji detection and tokenization helpers.
 * Matches all Pictographic / Emoji_Presentation sequences (including keycaps,
 * regional flags, skin-tone modifiers, ZWJ compounds, and dingbat status symbols
 * such as U+26A0 / U+2699 / U+2139 / U+2605) while excluding plain ASCII digits/#/*,
 * ©/®/™, standard mathematical operators, arrows (← → ↔), and box-drawing glyphs.
 */
const EMOJI_PATTERN =
  "(?:[#*0-9]\\uFE0F?\\u20E3|[\\u{1F1E6}-\\u{1F1FF}]{2}|(?!(?:[\\u00A9\\u00AE\\u2122\\u2194-\\u2199\\u21A9\\u21AA])(?!\\uFE0F))(?:\\p{Extended_Pictographic}|\\p{Emoji_Presentation}|[\\u26A0\\u2699\\u2139\\u2714\\u2716\\u270F\\u2764\\u2605\\u2B50])(?:\\uFE0F|[\\u{1F3FB}-\\u{1F3FF}])?(?:\\u200D(?:\\p{Extended_Pictographic}|\\p{Emoji_Presentation}|[\\u2640\\u2642\\u2695\\u2696\\u2708])(?:\\uFE0F|[\\u{1F3FB}-\\u{1F3FF}])?)*)";

const EMOJI_TEST_RE = new RegExp(EMOJI_PATTERN, "u");

export function createEmojiGlobalRegex(): RegExp {
  return new RegExp(EMOJI_PATTERN, "gu");
}

export function containsEmoji(text: string | null | undefined): boolean {
  if (!text) return false;
  return EMOJI_TEST_RE.test(text);
}

export interface EmojiSegment {
  emoji: boolean;
  value: string;
}

export function splitEmojiTokens(text: string): EmojiSegment[] {
  if (!text || !EMOJI_TEST_RE.test(text)) {
    return text ? [{ emoji: false, value: text }] : [];
  }
  const re = createEmojiGlobalRegex();
  const segments: EmojiSegment[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = re.exec(text)) !== null) {
    if (match.index > lastIndex) {
      segments.push({ emoji: false, value: text.slice(lastIndex, match.index) });
    }
    segments.push({ emoji: true, value: match[0] });
    lastIndex = match.index + match[0].length;
  }
  if (lastIndex < text.length) {
    segments.push({ emoji: false, value: text.slice(lastIndex) });
  }
  return segments;
}
