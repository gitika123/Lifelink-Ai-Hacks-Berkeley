/**
 * A minimal, controllable EventSource stub for driving the SSE client in tests.
 * It mimics the subset of the browser EventSource API used by
 * `EventStreamClient`: `addEventListener`, `onopen`, `onerror`, and `close`.
 */

export type FakeESHandlers = {
  open: Array<() => void>;
  error: Array<() => void>;
  [event: string]: Array<(data: unknown) => void>;
};

export class FakeEventSource {
  static instances: FakeEventSource[] = [];
  static last(): FakeEventSource {
    const inst = FakeEventSource.instances[FakeEventSource.instances.length - 1];
    if (!inst) throw new Error("no FakeEventSource created");
    return inst;
  }
  static reset(): void {
    FakeEventSource.instances = [];
  }

  url: string;
  closed = false;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  private handlers: FakeESHandlers = { open: [], error: [] };

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  addEventListener(event: string, handler: (data: unknown) => void): void {
    if (!this.handlers[event]) this.handlers[event] = [];
    this.handlers[event].push(handler);
  }

  removeEventListener(event: string, handler: (data: unknown) => void): void {
    const arr = this.handlers[event];
    if (!arr) return;
    this.handlers[event] = arr.filter((h) => h !== handler);
  }

  close(): void {
    this.closed = true;
  }

  // -- test drivers ------------------------------------------------------

  fireOpen(): void {
    this.onopen?.();
    for (const h of this.handlers.open) h();
  }

  fireError(): void {
    this.onerror?.();
    for (const h of this.handlers.error) h();
  }

  fireEvent(event: string, data: unknown): void {
    const arr = this.handlers[event];
    if (!arr) return;
    const me = { data: typeof data === "string" ? data : JSON.stringify(data) };
    for (const h of arr) h(me as unknown as MessageEvent);
  }
}
