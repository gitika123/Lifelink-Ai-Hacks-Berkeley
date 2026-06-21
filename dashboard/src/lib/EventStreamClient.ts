/**
 * Read-only SSE client for the Issue 013 event stream.
 *
 * Responsibilities:
 *   1. Backfill recent history from `GET /events?limit=N` (so the dashboard is
 *      not empty on first paint).
 *   2. Open `GET /events/stream` via `EventSource` and emit live envelopes.
 *   3. Track connection status and reconnect with exponential backoff after
 *      errors or the server's `lifelink-end` (inactivity timeout) event.
 *   4. Deduplicate events by id across backfill + stream + reconnects.
 *
 * It NEVER writes anything and NEVER touches the agents. If the API is down,
 * `onStatus("disconnected")` fires and the client keeps retrying — the agents
 * are unaffected because the API itself is read-only and decoupled (Issue 013).
 *
 * The `EventSource` constructor is injectable so tests can drive a fake stream.
 */

import type { ConnectionStatus, EventEnvelope } from "../types";
import {
  HISTORY_LIMIT,
  RECONNECT_BASE_DELAY_MS,
  RECONNECT_MAX_DELAY_MS,
} from "../config";

export interface EventStreamClientOptions {
  /** Base URL of the Issue 013 event API, e.g. http://127.0.0.1:8088. */
  apiUrl: string;
  /** Optional injectable EventSource constructor (for tests). */
  EventSourceCtor?: typeof EventSource;
  /** Optional fetch implementation (for tests). */
  fetchImpl?: typeof fetch;
  /** Backfill page size. */
  historyLimit?: number;
  /** Base reconnect delay (ms). */
  baseReconnectDelayMs?: number;
  /** Max reconnect delay (ms). */
  maxReconnectDelayMs?: number;
  /** Filter the stream to a single order (optional). */
  orderId?: string;
}

export interface EventStreamCallbacks {
  onEvent: (event: EventEnvelope) => void;
  onStatus: (status: ConnectionStatus) => void;
}

type EventSourceCtor = typeof EventSource;

const STREAM_EVENT = "lifelink-event";
const END_EVENT = "lifelink-end";
const ERROR_EVENT = "lifelink-error";

export class EventStreamClient {
  private readonly opts: Required<
    Omit<EventStreamClientOptions, "orderId">
  > & { orderId?: string };
  private readonly cb: EventStreamCallbacks;
  private readonly EventSourceCtor: EventSourceCtor;
  private readonly fetchImpl: typeof fetch;

  private seen = new Set<string>();
  private es: EventSource | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private attempt = 0;
  private stopped = false;

  constructor(opts: EventStreamClientOptions, cb: EventStreamCallbacks) {
    this.opts = {
      apiUrl: opts.apiUrl,
      EventSourceCtor: opts.EventSourceCtor ?? EventSource,
      fetchImpl: opts.fetchImpl ?? fetch,
      historyLimit: opts.historyLimit ?? HISTORY_LIMIT,
      baseReconnectDelayMs: opts.baseReconnectDelayMs ?? RECONNECT_BASE_DELAY_MS,
      maxReconnectDelayMs: opts.maxReconnectDelayMs ?? RECONNECT_MAX_DELAY_MS,
      orderId: opts.orderId,
    };
    this.cb = cb;
    this.EventSourceCtor = this.opts.EventSourceCtor;
    this.fetchImpl = this.opts.fetchImpl;
  }

  /** Begin backfill + streaming. Safe to call once. */
  start(): void {
    if (this.stopped) return;
    this.cb.onStatus("connecting");
    void this.backfillThenStream();
  }

  /** Stop the client and release the EventSource. No more callbacks fire. */
  stop(): void {
    this.stopped = true;
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.closeStream();
  }

  // -- internals ---------------------------------------------------------

  private async backfillThenStream(): Promise<void> {
    try {
      await this.backfill();
    } catch {
      // History backfill failed (API down). We still try to open the stream so
      // we reconnect as soon as the API comes back.
      if (!this.stopped) this.cb.onStatus("disconnected");
    }
    if (!this.stopped) this.openStream();
  }

  private async backfill(): Promise<void> {
    const url = new URL("/events", this.opts.apiUrl);
    url.searchParams.set("limit", String(this.opts.historyLimit));
    if (this.opts.orderId) url.searchParams.set("order_id", this.opts.orderId);
    const res = await this.fetchImpl(url.toString());
    if (!res.ok) throw new Error(`history ${res.status}`);
    const data = (await res.json()) as EventEnvelope[];
    for (const e of data) this.emit(e);
  }

  private openStream(): void {
    if (this.stopped) return;
    this.closeStream();
    const url = new URL("/events/stream", this.opts.apiUrl);
    if (this.opts.orderId) url.searchParams.set("order_id", this.opts.orderId);

    let es: EventSource;
    try {
      es = new this.EventSourceCtor(url.toString());
    } catch {
      this.scheduleReconnect();
      return;
    }
    this.es = es;

    es.onopen = () => {
      if (this.stopped) return;
      this.attempt = 0;
      this.cb.onStatus("connected");
    };

    es.addEventListener(STREAM_EVENT, (raw) => {
      if (this.stopped) return;
      const envelope = parseSSEData((raw as MessageEvent).data);
      if (envelope) this.emit(envelope);
    });

    es.addEventListener(END_EVENT, () => {
      // Server-side inactivity timeout: reconnect to keep watching.
      if (this.stopped) return;
      this.cb.onStatus("connecting");
      this.scheduleReconnect();
    });

    es.addEventListener(ERROR_EVENT, () => {
      if (this.stopped) return;
      this.cb.onStatus("disconnected");
      this.scheduleReconnect();
    });

    es.onerror = () => {
      if (this.stopped) return;
      this.cb.onStatus("disconnected");
      this.scheduleReconnect();
    };
  }

  private scheduleReconnect(): void {
    this.closeStream();
    if (this.stopped) return;
    const delay = Math.min(
      this.opts.baseReconnectDelayMs * 2 ** this.attempt,
      this.opts.maxReconnectDelayMs,
    );
    this.attempt += 1;
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      if (this.stopped) return;
      this.cb.onStatus("connecting");
      this.openStream();
    }, delay);
  }

  private closeStream(): void {
    if (this.es) {
      try {
        this.es.close();
      } catch {
        /* ignore */
      }
      this.es = null;
    }
  }

  private emit(event: EventEnvelope): void {
    if (this.seen.has(event.id)) return;
    this.seen.add(event.id);
    this.cb.onEvent(event);
  }
}

function parseSSEData(data: unknown): EventEnvelope | null {
  if (typeof data !== "string") return null;
  try {
    return JSON.parse(data) as EventEnvelope;
  } catch {
    return null;
  }
}
