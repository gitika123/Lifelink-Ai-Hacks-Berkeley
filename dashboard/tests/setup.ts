import "@testing-library/jest-dom/vitest";

// jsdom does not implement layout, so React Flow's measurement hooks return 0.
// Provide a minimal getBoundingClientRect so nodes render without throwing.
if (!Element.prototype.getBoundingClientRect) {
  Element.prototype.getBoundingClientRect = () => ({
    width: 0,
    height: 0,
    top: 0,
    left: 0,
    right: 0,
    bottom: 0,
    x: 0,
    y: 0,
    toJSON: () => ({}),
  });
}

// React Flow uses ResizeObserver; jsdom does not provide it.
class ResizeObserverStub {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}
(globalThis as unknown as { ResizeObserver: typeof ResizeObserverStub }).ResizeObserver =
  ResizeObserverStub;
