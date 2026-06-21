/**
 * Dashboard runtime configuration. The event API (Issue 013) is read-only and
 * runs independently of the uAgents bureau; the dashboard points at it via the
 * `VITE_EVENT_API_URL` env var (see `.env.example`). Killing the API never
 * affects the agents — the dashboard simply degrades to a disconnected state.
 */

const DEFAULT_API_URL = "http://127.0.0.1:8088";

function readEnv(name: string, fallback: string): string {
  // Vite exposes import.meta.env.* for VITE_-prefixed vars at build time.
  // We read defensively so the config module is safe to import in tests.
  try {
    const raw = (import.meta as unknown as { env?: Record<string, string> }).env
      ?.[name];
    return raw && raw.trim() ? raw.trim() : fallback;
  } catch {
    return fallback;
  }
}

export const EVENT_API_URL = readEnv("VITE_EVENT_API_URL", DEFAULT_API_URL);

/** How many recent events to backfill from `/events` before opening the SSE stream. */
export const HISTORY_LIMIT = 200;

/** Base reconnect delay (ms) for the SSE stream after an error / inactivity end. */
export const RECONNECT_BASE_DELAY_MS = 800;

/** Max reconnect delay (ms) — exponential backoff is capped here. */
export const RECONNECT_MAX_DELAY_MS = 8000;
