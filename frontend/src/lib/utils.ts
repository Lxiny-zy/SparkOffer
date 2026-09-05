import { clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs) {
  return twMerge(clsx(inputs));
}

/** Read browser storage without making restricted/private contexts fatal. */
export function safeStorageGet(key: string): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

/** Persist browser storage when available; callers can continue in-memory. */
export function safeStorageSet(key: string, value: string): boolean {
  if (typeof window === "undefined") return false;
  try {
    window.localStorage.setItem(key, value);
    return true;
  } catch {
    return false;
  }
}

/** Remove a browser storage entry without failing in restricted contexts. */
export function safeStorageRemove(key: string): boolean {
  if (typeof window === "undefined") return false;
  try {
    window.localStorage.removeItem(key);
    return true;
  } catch {
    return false;
  }
}

/** Scroll an element within its nearest scrollable container without moving
 * unrelated ancestors (notably the fixed app shell and sidebars). */
export function scrollToElement(element: HTMLElement | null, behavior: ScrollBehavior = "smooth") {
  if (!element || typeof window === "undefined") return;

  let parent = element.parentElement;
  while (parent) {
    const style = window.getComputedStyle(parent);
    const scrollable = /(auto|scroll)/.test(style.overflowY) && parent.scrollHeight > parent.clientHeight;
    if (scrollable) {
      const parentRect = parent.getBoundingClientRect();
      const elementRect = element.getBoundingClientRect();
      const nextTop = parent.scrollTop + elementRect.top - parentRect.top - 24;
      parent.scrollTo({ top: Math.max(0, nextTop), behavior });
      return;
    }
    parent = parent.parentElement;
  }

  const top = window.scrollY + element.getBoundingClientRect().top - 24;
  window.scrollTo({ top: Math.max(0, top), behavior });
}
