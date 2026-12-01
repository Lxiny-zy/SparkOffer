// Older, unscoped keys cannot be attributed to the person now signed in. Do not
// migrate, display, or delete their contents on that person's behalf.
export function userDraftKey(userId: string | null | undefined, key: string): string | null {
  return userId && key ? `draft:v2:${encodeURIComponent(userId)}:${key}` : null;
}

export function clearUserDrafts(userId: string | undefined): void {
  if (!userId) return;
  const prefix = `draft:v2:${encodeURIComponent(userId)}:`;
  try {
    for (let i = localStorage.length - 1; i >= 0; i--) {
      const key = localStorage.key(i);
      if (key?.startsWith(prefix)) localStorage.removeItem(key);
    }
  } catch { /* storage may be unavailable */ }
}
