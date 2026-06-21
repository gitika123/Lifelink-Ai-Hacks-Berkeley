/**
 * React hook that owns an `EventStreamClient` and exposes the live, deduped
 * event list + connection status to the dashboard. Read-only by construction.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { EVENT_API_URL } from "../config";
import { EventStreamClient } from "../lib/EventStreamClient";
import type { ConnectionStatus, EventEnvelope } from "../types";

export interface UseEventStreamOptions {
  apiUrl?: string;
  /** Optional order filter for the stream (used by the per-order replay view). */
  orderId?: string;
  /** Inject a custom EventSource constructor (tests). */
  EventSourceCtor?: typeof EventSource;
  /** Inject a custom fetch (tests). */
  fetchImpl?: typeof fetch;
}

export interface UseEventStreamResult {
  events: EventEnvelope[];
  status: ConnectionStatus;
  /** True until the first backfill attempt resolves (history or failure). */
  ready: boolean;
  clear: () => void;
}

export function useEventStream(
  options: UseEventStreamOptions = {},
): UseEventStreamResult {
  const { apiUrl = EVENT_API_URL, orderId, EventSourceCtor, fetchImpl } = options;

  const [events, setEvents] = useState<EventEnvelope[]>([]);
  const [status, setStatus] = useState<ConnectionStatus>("connecting");
  const [ready, setReady] = useState(false);

  // Keep the latest events in a ref so the SSE callbacks can append without
  // stale-closure issues; mirror into state for renders.
  const eventsRef = useRef<EventEnvelope[]>([]);
  const readyRef = useRef(false);

  const appendEvent = useCallback((event: EventEnvelope) => {
    eventsRef.current = [...eventsRef.current, event];
    setEvents(eventsRef.current);
    if (!readyRef.current) {
      readyRef.current = true;
      setReady(true);
    }
  }, []);

  const markReady = useCallback(() => {
    if (!readyRef.current) {
      readyRef.current = true;
      setReady(true);
    }
  }, []);

  useEffect(() => {
    eventsRef.current = [];
    readyRef.current = false;
    setEvents([]);
    setReady(false);
    setStatus("connecting");

    const client = new EventStreamClient(
      {
        apiUrl,
        orderId,
        EventSourceCtor,
        fetchImpl,
      },
      {
        onEvent: appendEvent,
        onStatus: (s) => {
          setStatus(s);
          // Any status update implies the backfill attempt finished (ok or
          // failed); the dashboard should render even if the API is down.
          markReady();
        },
      },
    );
    client.start();
    return () => {
      client.stop();
    };
  }, [apiUrl, orderId, EventSourceCtor, fetchImpl, appendEvent, markReady]);

  const clear = useCallback(() => {
    eventsRef.current = [];
    setEvents([]);
  }, []);

  return useMemo(
    () => ({ events, status, ready, clear }),
    [events, status, ready, clear],
  );
}
