export const ALL_SUGGESTED_QUESTIONS = [
  "Redis 缓存穿透、缓存击穿、缓存雪崩的区别和解决方案？",
  "Python 的 GIL 是什么？它如何影响多线程？",
  "TCP 三次握手和四次挥手的过程是什么？",
  "数据库索引的原理是什么？B+ 树和哈希索引的区别？",
  "什么是 RESTful API？它和 GraphQL 有什么区别？",
  "Docker 和虚拟机的区别是什么？容器的隔离原理？",
  "进程和线程的区别？协程又是什么？",
  "HTTP/2 相比 HTTP/1.1 有哪些改进？",
  "什么是 CAP 定理？在分布式系统中如何取舍？",
  "React 的虚拟 DOM 是如何工作的？diff 算法的原理？",
  "什么是死锁？如何预防和检测死锁？",
  "OAuth 2.0 的授权流程是怎样的？",
  "微服务架构的优缺点？什么场景适合用微服务？",
  "什么是事件循环（Event Loop）？Node.js 的事件循环机制？",
  "数据库事务的 ACID 特性分别是什么？",
  "什么是 JWT？它和 Session 认证的区别？",
  "Linux 中软链接和硬链接的区别？",
  "什么是一致性哈希？它解决了什么问题？",
  "Git rebase 和 merge 的区别？什么时候用哪个？",
  "WebSocket 和 HTTP 长轮询的区别？各自的适用场景？",
];

export const SUGGESTED_COUNT = 4;

export const MAX_IMAGES = 4;
export const MAX_IMAGE_BYTES = 6 * 1024 * 1024;
export const ACCEPTED_IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp", "image/gif"];

export function readFileAsDataURL(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

export async function createQAIngestIdempotencyKey(sessionId: string, content: string): Promise<string> {
  const payload = `${sessionId}\u0000${content}`;
  try {
    const subtle = globalThis.crypto?.subtle;
    if (subtle) {
      const digest = await subtle.digest("SHA-256", new TextEncoder().encode(payload));
      const hex = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
      return `qa-ingest:${hex}`;
    }
  } catch {
    // Deterministic fallback for restricted browser contexts without Web Crypto.
  }
  let first = 0x811c9dc5;
  let second = 0x9e3779b9;
  for (let index = 0; index < payload.length; index += 1) {
    const code = payload.charCodeAt(index);
    first = Math.imul(first ^ code, 0x01000193);
    second = Math.imul(second ^ code, 0x5bd1e995);
  }
  return `qa-ingest:${(first >>> 0).toString(16)}${(second >>> 0).toString(16)}:${payload.length.toString(36)}`;
}

export function pickRandomQuestions(pool: string[], count: number): string[] {
  const shuffled = [...pool];
  for (let i = shuffled.length - 1; i > 0; i -= 1) {
    const j = Math.floor(Math.random() * (i + 1));
    [shuffled[i], shuffled[j]] = [shuffled[j], shuffled[i]];
  }
  return shuffled.slice(0, count);
}
