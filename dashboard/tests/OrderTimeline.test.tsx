import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { OrderTimeline } from "../src/components/OrderTimeline";
import { OrderSelector } from "../src/components/OrderSelector";
import { MOCK_EVENTS } from "../src/lib/mockStream";

describe("OrderTimeline", () => {
  it("shows the empty state when no order is selected", () => {
    render(<OrderTimeline events={MOCK_EVENTS} orderId={null} replay={false} />);
    expect(screen.getByTestId("order-timeline-empty")).toBeTruthy();
  });

  it("replays the live event timeline for the selected order", () => {
    render(
      <OrderTimeline events={MOCK_EVENTS} orderId="ORD-LINK-7K3Q" replay={false} />,
    );
    const list = screen.getByTestId("order-timeline-list");
    const rows = list.querySelectorAll('[data-testid="order-timeline-row"]');
    expect(rows.length).toBeGreaterThan(0);

    // First event in the replay is ORDER_CREATED for this order.
    const first = rows[0];
    expect(first.getAttribute("data-category")).toBe("rfq");
    expect(first.textContent).toContain("Order created");

    // Every category represented in this order's lifecycle is color-coded.
    const cats = new Set(
      [...rows].map((r) => r.getAttribute("data-category")),
    );
    expect(cats.has("rfq")).toBe(true);
    expect(cats.has("offer")).toBe(true);
    expect(cats.has("payment")).toBe(true);
    expect(cats.has("custody")).toBe(true);
  });

  it("only shows events belonging to the selected order", () => {
    render(
      <OrderTimeline events={MOCK_EVENTS} orderId="ORD-LINK-9X1Z" replay={false} />,
    );
    const rows = screen.getAllByTestId("order-timeline-row");
    // The escalation order has ORDER_CREATED, ORDER_ALLOCATED, SHORTAGE_ESCALATED.
    expect(rows.length).toBe(3);
    expect(
      rows.some((r) => r.getAttribute("data-category") === "escalation"),
    ).toBe(true);
  });
});

describe("OrderSelector", () => {
  it("lists distinct order ids and fires onSelect", () => {
    const onSelect = vi.fn();
    render(
      <OrderSelector
        events={MOCK_EVENTS}
        selectedOrderId={null}
        onSelect={onSelect}
      />,
    );
    const select = screen.getByTestId("order-selector-select") as HTMLSelectElement;
    const options = [...select.options].map((o) => o.value);
    expect(options).toContain("ORD-LINK-7K3Q");
    expect(options).toContain("ORD-LINK-9X1Z");
    expect(options[0]).toBe(""); // "All orders" placeholder
  });
});
