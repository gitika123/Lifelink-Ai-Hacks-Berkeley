import { describe, expect, it } from "vitest";
import {
  CATEGORY_COLORS,
  buildMesh,
  classifyMessage,
  collectOrderIds,
  deriveEdge,
  eventsForOrder,
  nodeLabel,
  normalizeInstanceId,
} from "../src/lib/classify";
import { MOCK_EVENTS } from "../src/lib/mockStream";
import type { EventEnvelope } from "../src/types";

function env(p: Partial<EventEnvelope> & Pick<EventEnvelope, "type" | "actor">): EventEnvelope {
  return {
    id: p.id ?? "e1",
    order_id: p.order_id ?? "ORD-1",
    timestamp: p.timestamp ?? "2026-01-01T00:00:00Z",
    actor: p.actor,
    actor_id: p.actor_id ?? p.actor,
    type: p.type,
    summary: p.summary ?? p.type,
    amount: p.amount ?? null,
    tx_hash: p.tx_hash ?? null,
    payload: p.payload ?? {},
  };
}

describe("normalizeInstanceId", () => {
  it("strips agent-path prefixes", () => {
    expect(normalizeInstanceId("center", "center-agent-center-1")).toBe("center-1");
    expect(normalizeInstanceId("donor", "donor-agent-donor-2")).toBe("donor-2");
    expect(normalizeInstanceId("center", "center-3")).toBe("center-3");
  });

  it("adds a category prefix when missing", () => {
    expect(normalizeInstanceId("donor", "2")).toBe("donor-2");
    expect(normalizeInstanceId("center", "4")).toBe("center-4");
  });
});

describe("nodeLabel", () => {
  it("labels singletons and numbered instances", () => {
    expect(nodeLabel("hospital", "hospital")).toBe("Hospital");
    expect(nodeLabel("orchestrator", "orchestrator")).toBe("Orchestrator");
    expect(nodeLabel("courier", "courier")).toBe("Courier");
    expect(nodeLabel("center", "center-1")).toBe("Center 1");
    expect(nodeLabel("donor", "donor-2")).toBe("Donor 2");
  });
});

describe("classifyMessage", () => {
  it("maps each event type to its Issue 014 color category", () => {
    const cases: Array<[string, keyof typeof CATEGORY_COLORS]> = [
      ["ORDER_CREATED", "rfq"],
      ["ALLOCATION_PROPOSED", "rfq"],
      ["ORDER_ALLOCATED", "offer"],
      ["DONOR_ACCEPTED", "offer"],
      ["UNITS_IN_TESTING", "offer"],
      ["RESERVE_HEDGE_CREATED", "offer"],
      ["RESERVE_RESOLVED", "offer"],
      ["ORDER_FULFILLED_FROM_STOCK", "offer"],
      ["PAYMENT_AUTHORIZED", "payment"],
      ["PAYMENT_CAPTURED", "payment"],
      ["PAYMENT_CANCELLED", "payment"],
      ["PAYMENT_FINALIZED", "payment"],
      ["CUSTODY_DISPATCH_RECEIVE", "custody"],
      ["SHORTAGE_ESCALATED", "escalation"],
    ];
    for (const [type, category] of cases) {
      expect(classifyMessage(env({ type, actor: "orchestrator" }))).toBe(category);
    }
  });

  it("falls back to a sensible category for unknown types", () => {
    expect(classifyMessage(env({ type: "SOMETHING_NEW", actor: "center" }))).toBe(
      "offer",
    );
  });
});

describe("deriveEdge", () => {
  it("routes ORDER_CREATED from hospital to orchestrator", () => {
    const e = deriveEdge(
      env({ type: "ORDER_CREATED", actor: "hospital", actor_id: "hospital-agent" }),
    );
    expect(e).toEqual({ source: "hospital", target: "orchestrator", category: "rfq" });
  });

  it("resolves a specific center node from payload.center_id", () => {
    const e = deriveEdge(
      env({
        type: "ORDER_ALLOCATED",
        actor: "center",
        actor_id: "center-agent-center-2",
        payload: { center_id: "center-2" },
      }),
    );
    expect(e.source).toBe("center-2");
    expect(e.target).toBe("orchestrator");
    expect(e.category).toBe("offer");
  });

  it("resolves a specific donor node from payload.donor_id", () => {
    const e = deriveEdge(
      env({
        type: "DONOR_ACCEPTED",
        actor: "donor",
        actor_id: "donor-agent-donor-3",
        payload: { donor_id: "donor-3" },
      }),
    );
    expect(e.source).toBe("donor-3");
    expect(e.target).toBe("orchestrator");
  });

  it("routes custody to the courier -> hospital edge", () => {
    const e = deriveEdge(
      env({ type: "CUSTODY_DISPATCH_RECEIVE", actor: "courier" }),
    );
    expect(e).toEqual({ source: "courier", target: "hospital", category: "custody" });
  });
});

describe("buildMesh", () => {
  it("produces baseline nodes even with no events", () => {
    const { nodes, edges } = buildMesh([]);
    const ids = nodes.map((n) => n.id).sort();
    expect(ids).toContain("hospital");
    expect(ids).toContain("orchestrator");
    expect(ids).toContain("courier");
    expect(ids.filter((i) => i.startsWith("center-"))).toHaveLength(3);
    expect(ids).toContain("donor-1");
    expect(edges).toEqual([]);
  });

  it("renders nodes + aggregated color-coded edges from a mock stream", () => {
    const { nodes, edges } = buildMesh(MOCK_EVENTS);

    // All five actor categories are present.
    const cats = new Set(nodes.map((n) => n.category));
    expect(cats).toEqual(
      new Set(["hospital", "center", "donor", "courier", "orchestrator"]),
    );

    // center-1 and center-2 were referenced by events, plus center-3 baseline.
    expect(nodes.find((n) => n.id === "center-1")?.eventCount).toBeGreaterThan(0);
    expect(nodes.find((n) => n.id === "center-2")?.eventCount).toBeGreaterThan(0);

    // Edges cover every category except escalation-only when filtered... here
    // the mock includes an escalation, so all five categories appear.
    const cats2 = new Set(edges.map((e) => e.category));
    expect(cats2).toEqual(
      new Set(["rfq", "offer", "payment", "custody", "escalation"]),
    );

    // Aggregation: the rfq edge hospital->orchestrator should exist with count.
    const rfq = edges.find(
      (e) => e.source === "hospital" && e.target === "orchestrator" && e.category === "rfq",
    );
    expect(rfq).toBeTruthy();
    expect(rfq!.count).toBeGreaterThanOrEqual(2); // two ORDER_CREATED events
  });

  it("is idempotent", () => {
    const a = buildMesh(MOCK_EVENTS);
    const b = buildMesh(MOCK_EVENTS);
    expect(a).toEqual(b);
  });
});

describe("order helpers", () => {
  it("collects distinct order ids most-recent first", () => {
    const ids = collectOrderIds(MOCK_EVENTS);
    expect(ids).toContain("ORD-LINK-7K3Q");
    expect(ids).toContain("ORD-LINK-9X1Z");
  });

  it("filters and sorts events for one order", () => {
    const list = eventsForOrder(MOCK_EVENTS, "ORD-LINK-7K3Q");
    expect(list.length).toBeGreaterThan(0);
    expect(list.every((e) => e.order_id === "ORD-LINK-7K3Q")).toBe(true);
    // Oldest-first: first event is ORDER_CREATED.
    expect(list[0].type).toBe("ORDER_CREATED");
  });
});
