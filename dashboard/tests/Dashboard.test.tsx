import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen } from "@testing-library/react";
import { Dashboard } from "../src/components/Dashboard";
import { FakeEventSource } from "./FakeEventSource";

function failingFetch(): typeof fetch {
  return vi.fn(
    async () => new Response("nope", { status: 503 }),
  ) as unknown as typeof fetch;
}

async function flush() {
  await act(async () => {
    await vi.runAllTimersAsync();
  });
}

describe("Dashboard resilience", () => {
  beforeEach(() => FakeEventSource.reset());
  afterEach(() => vi.useRealTimers());

  it("renders a disconnected state when the event API is unreachable", async () => {
    vi.useFakeTimers();
    render(
      <Dashboard
        apiUrl="http://test"
        EventSourceCtor={FakeEventSource as unknown as typeof EventSource}
        fetchImpl={failingFetch()}
      />,
    );
    await flush();

    const status = screen.getByTestId("connection-status");
    expect(status.getAttribute("data-status")).toBe("disconnected");
    // The dashboard still renders the graph shell + the "agents unaffected" note.
    expect(screen.getByTestId("agent-mesh")).toBeTruthy();
    expect(status.textContent).toMatch(/unaffected/i);
  });

  it("goes live once the API recovers on reconnect", async () => {
    vi.useFakeTimers();
    render(
      <Dashboard
        apiUrl="http://test"
        EventSourceCtor={FakeEventSource as unknown as typeof EventSource}
        fetchImpl={failingFetch()}
      />,
    );
    await flush();
    expect(screen.getByTestId("connection-status").getAttribute("data-status")).toBe(
      "disconnected",
    );

    // On the next reconnect attempt the EventSource opens successfully.
    const es = FakeEventSource.last();
    await act(async () => {
      es.fireOpen();
    });
    expect(screen.getByTestId("connection-status").getAttribute("data-status")).toBe(
      "connected",
    );
  });
});
