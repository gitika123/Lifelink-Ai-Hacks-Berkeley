import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { AgentMesh } from "../src/components/AgentMesh";
import { buildFlowGraph } from "../src/lib/buildFlowGraph";
import { MOCK_EVENTS } from "../src/lib/mockStream";

describe("buildFlowGraph (pure node/edge derivation)", () => {
  it("produces animated, color-coded edges for every message category", () => {
    const { nodes, edges, edgeCategories } = buildFlowGraph(MOCK_EVENTS, {
      selectedOrderId: null,
      filterToSelectedOrder: false,
    });

    // All five actor categories present as nodes.
    const cats = new Set(nodes.map((n) => n.data.category));
    expect(cats).toEqual(
      new Set(["hospital", "center", "donor", "courier", "orchestrator"]),
    );

    // Every Issue 014 category is represented on at least one edge.
    expect(edgeCategories.sort()).toEqual(
      ["custody", "escalation", "offer", "payment", "rfq"].sort(),
    );

    // Edges are animated and carry their category color in the stroke style.
    const rfqEdge = edges.find(
      (e) =>
        e.source === "hospital" &&
        e.target === "orchestrator" &&
        (e.data as { category: string }).category === "rfq",
    );
    expect(rfqEdge).toBeTruthy();
    expect(rfqEdge!.animated).toBe(true);
    expect((rfqEdge!.style as { stroke: string }).stroke).toBe("#2563eb"); // blue

    const escalationEdge = edges.find(
      (e) => (e.data as { category: string }).category === "escalation",
    );
    expect((escalationEdge!.style as { stroke: string }).stroke).toBe("#dc2626"); // red

    const custodyEdge = edges.find(
      (e) => (e.data as { category: string }).category === "custody",
    );
    expect((custodyEdge!.style as { stroke: string }).stroke).toBe("#7c3aed"); // purple
  });

  it("aggregates repeated same-category edges and labels them with a count", () => {
    const { edges } = buildFlowGraph(MOCK_EVENTS, {
      selectedOrderId: null,
      filterToSelectedOrder: false,
    });
    const rfq = edges.find((e) => e.label?.toString().startsWith("RFQ"));
    expect(rfq?.label).toMatch(/RFQ ×\d+/);
  });
});

describe("AgentMesh (component)", () => {
  it("renders one node per agent from a mock event stream", () => {
    render(
      <AgentMesh
        events={MOCK_EVENTS}
        selectedOrderId={null}
        filterToSelectedOrder={false}
      />,
    );

    expect(screen.getByTestId("agent-node-hospital")).toBeTruthy();
    expect(screen.getByTestId("agent-node-orchestrator")).toBeTruthy();
    expect(screen.getByTestId("agent-node-courier")).toBeTruthy();
    expect(screen.getByTestId("agent-node-center-1")).toBeTruthy();
    expect(screen.getByTestId("agent-node-center-2")).toBeTruthy();
    expect(screen.getByTestId("agent-node-center-3")).toBeTruthy();
    expect(screen.getByTestId("agent-node-donor-1")).toBeTruthy();
    expect(screen.getByTestId("agent-node-donor-2")).toBeTruthy();
  });

  it("exposes the color-coded edge category mix via data attributes", () => {
    render(
      <AgentMesh
        events={MOCK_EVENTS}
        selectedOrderId={null}
        filterToSelectedOrder={false}
      />,
    );
    const mesh = screen.getByTestId("agent-mesh");
    const categories = (mesh.getAttribute("data-edge-categories") ?? "").split(",");
    expect(categories).toContain("rfq");
    expect(categories).toContain("offer");
    expect(categories).toContain("payment");
    expect(categories).toContain("custody");
    expect(categories).toContain("escalation");
    expect(Number(mesh.getAttribute("data-edge-count"))).toBeGreaterThan(0);
  });

  it("shows event counts on nodes that produced activity", () => {
    render(
      <AgentMesh
        events={MOCK_EVENTS}
        selectedOrderId={null}
        filterToSelectedOrder={false}
      />,
    );
    const hospital = screen.getByTestId("agent-node-hospital");
    expect(Number(hospital.getAttribute("data-event-count"))).toBeGreaterThan(0);
    const orchestrator = screen.getByTestId("agent-node-orchestrator");
    expect(Number(orchestrator.getAttribute("data-event-count"))).toBeGreaterThan(0);
  });

  it("renders an empty (baseline) mesh with no events", () => {
    render(
      <AgentMesh events={[]} selectedOrderId={null} filterToSelectedOrder={false} />,
    );
    expect(screen.getByTestId("agent-node-hospital")).toBeTruthy();
    expect(screen.getByTestId("agent-node-orchestrator")).toBeTruthy();
    expect(screen.getByTestId("agent-node-courier")).toBeTruthy();
    expect(Number(screen.getByTestId("agent-mesh").getAttribute("data-edge-count"))).toBe(0);
  });
});
