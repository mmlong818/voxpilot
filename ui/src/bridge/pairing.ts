/**
 * Remote pairing URL helpers for Web & Mobile PWA remote control.
 *
 * Format: `<web-origin>/?brain=<encoded-ws-url>#token=<encoded-token>`
 * Putting the token in the URL hash fragment prevents it from being sent in
 * HTTP request logs or Referer headers, and the UI clears the hash immediately
 * after reading it into memory.
 */

export interface PairingConfig {
  brainUrl?: string;
  token?: string;
}

export function parsePairingFromLocation(search: string, hash: string): PairingConfig {
  const result: PairingConfig = {};
  const qs = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
  const brain = qs.get("brain")?.trim();
  if (brain && (brain.startsWith("ws://") || brain.startsWith("wss://"))) {
    result.brainUrl = brain;
  }
  const cleanHash = hash.startsWith("#") ? hash.slice(1) : hash;
  const hp = new URLSearchParams(cleanHash);
  const token = hp.get("token")?.trim();
  if (token) {
    result.token = token;
  }
  return result;
}

export function buildPairingUrl(webOrigin: string, brainUrl: string, token: string): string {
  const base = webOrigin.replace(/\/+$/, "");
  const query = `?brain=${encodeURIComponent(brainUrl.trim())}`;
  const frag = token.trim() ? `#token=${encodeURIComponent(token.trim())}` : "";
  return `${base}/${query}${frag}`;
}

export function isInsecureRemoteWs(wsUrl: string): boolean {
  try {
    const u = new URL(wsUrl);
    if (u.protocol !== "ws:") return false;
    const host = u.hostname.toLowerCase();
    return host !== "127.0.0.1" && host !== "localhost" && host !== "::1" && host !== "[::1]";
  } catch {
    return false;
  }
}
