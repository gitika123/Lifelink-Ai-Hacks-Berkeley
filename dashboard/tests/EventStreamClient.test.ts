import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { EventStreamClient } from "../src/lib/EventStreamClient";
import { FakeEventSource } from "./FakeEventSource";
import type { ConnectionStatus, EventEnvelope } from "../src/types";

function makeEnv(id: string, type: string): EventEnvelope {
  return {
    id,
    order_id: "ORD-1",
    timestamp: "2026-01-01T00:00:00Z",
    actor: "hospital",
    actor_id: "hospital-agent",
    type,
    summary: type,
    amount: null,
    tx_hash: null,
    payload: {},
  };
}

function fakeFetch(payload: EventEnvelope[]): typeof fetch {
  return vi.fn(
    async () =>
      new Response(JSON.stringify(payload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
  ) as unknown as typeof fetch;
}

describe("EventStreamClient", () => {
  beforeEach(() => FakeEventSource.reset());
  afterEach(() => vi.useRealTimers());

  it("backfills history then streams live events, deduping by id", async () => {
    vi.useFakeTimers();
    const history = [makeEnv("h1", "ORDER_CREATED")];
    const events: EventEnvelope[] = [];
    const statuses: ConnectionStatus[] = [];

    const client = new EventStreamClient(
      {
        apiUrl: "http://test",
        EventSourceCtor: FakeEventSource as unknown as typeof EventSource,
        fetchImpl: fakeFetch(history),
        baseReconnectDelayMs: 10,
        maxReconnectDelayMs: 50,
      },
      {
        onEvent: (e) => events.push(e),
        onStatus: (s) => statuses.push(s),
      },
    );
    client.start();
    // Flush the backfill promise.
    await vi.runAllTimersAsync();

    expect(events).toEqual([history[0]]);
    expect(statuses).toContain("connecting");

    const es = FakeEventSource.last();
    es.fireOpen();
    expect(statuses.at(-1)).toBe("connected");

    // Live event with a new id is emitted; a duplicate of the backfilled id is not.
    es.fireEvent("lifelink-event", makeEnv("h1", "ORDER_CREATED")); // dup
    es.fireEvent("lifelink-event", makeEnv("s1", "ORDER_ALLOCATED")); // new
    await vi.runAllTimersAsync();

    expect(events.map((e) => e.id)).toEqual(["h1", "s1"]);
    client.stop();
  });

  it("degrades to disconnected and reconnects after an error", async () => {
    vi.useFakeTimers();
    const statuses: ConnectionStatus[] = [];
    const client = new EventStreamClient(
      {
        apiUrl: "http://test",
        EventSourceCtor: FakeEventSource as unknown as typeof EventSource,
        fetchImpl: fakeFetch([]),
        baseReconnectDelayMs: 10,
        maxReconnectDelayMs: 40,
      },
      { onEvent: () => {}, onStatus: (s) => statuses.push(s) },
    );
    client.start();
    await vi.runAllTimersAsync();

    const es1 = FakeEventSource.last();
    es1.fireOpen();
    es1.fireError();
    expect(statuses).toContain("disconnected");

    // Advance past the reconnect backoff -> a new EventSource is created.
    await vi.advanceTimersByTimeAsync(100);
    const es2 = FakeEventSource.last();
    expect(es2).not.toBe(es1);
    expect(es1.closed).toBe(true);
    client.stop();
  });

  it("reconnects after the server's inactivity-end event", async () => {
    vi.useFakeTimers();
    const client = new EventStreamClient(
      {
        apiUrl: "http://test",
        EventSourceCtor: FakeEventSource as unknown as typeof EventSource,
        fetchImpl: fakeFetch([]),
        baseReconnectDelayMs: 5,
        maxReconnectDelayMs: 20,
      },
      { onEvent: () => {}, onStatus: () => {} },
    );
    client.start();
    await vi.runAllTimersAsync();
    const es1 = FakeEventSource.last();
    es1.fireOpen();
    es1.fireEvent("lifelink-end", { reason: "inactivity_timeout" });
    await vi.advanceTimersByTimeAsync(50);
    const es2 = FakeEventSource.last();
    expect(es2).not.toBe(es1);
    client.stop();
  });

  it("treats a failed backfill as disconnected but still opens the stream", async () => {
    vi.useFakeTimers();
    const statuses: ConnectionStatus[] = [];
    const failingFetch = vi.fn(
      async () => new Response("nope", { status: 500 }),
    ) as unknown as typeof fetch;
    const client = new EventStreamClient(
      {
        apiUrl: "http://test",
        EventSourceCtor: FakeEventSource as unknown as typeof EventSource,
        fetchImpl: failingFetch,
        baseReconnectDelayMs: 5,
        maxReconnectDelayMs: 20,
      },
      { onEvent: () => {}, onStatus: (s) => statuses.push(s) },
    );
    client.start();
    await vi.runAllTimersAsync();
    expect(statuses).toContain("disconnected");
    // A stream attempt was still made.
    expect(FakeEventSource.instances.length).toBeGreaterThanOrEqual(1);
    client.stop();
  });
});
