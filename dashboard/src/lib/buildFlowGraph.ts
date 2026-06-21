/**
 * Pure projection from events -> React Flow nodes + edges. Extracted from
 * `AgentMesh` so it is unit-testable without relying on React Flow's SVG
 * rendering (which needs real layout dimensions and does not run in jsdom).
 */

import type { Edge, Node } from "@xyflow/react";
import {
  CATEGORY_COLORS,
  CATEGORY_LABELS,
  buildMesh,
} from "./classify";
import { dropSelfLoops, layoutNodes } from "./layout";
import type { EventEnvelope, MessageCategory } from "../types";
import type { AgentNodeData } from "../components/AgentNode";

export interface FlowGraph {
  nodes: Node<AgentNodeData>[];
  edges: Edge[];
  /** Distinct message categories present on the edges (for the legend / tests). */
  edgeCategories: MessageCategory[];
}

export interface BuildFlowGraphOptions {
  selectedOrderId: string | null;
  /** When true, only events for the selected order drive the graph. */
  filterToSelectedOrder: boolean;
}

export function buildFlowGraph(
  events: EventEnvelope[],
  opts: BuildFlowGraphOptions,
): FlowGraph {
  const source =
    opts.filterToSelectedOrder && opts.selectedOrderId
      ? events.filter((e) => e.order_id === opts.selectedOrderId)
      : events;

  const mesh = buildMesh(source);
  const positions = layoutNodes(mesh.nodes);
  const cleanEdges = dropSelfLoops(mesh.edges);

  const nodes: Node<AgentNodeData>[] = mesh.nodes.map((n) => ({
    id: n.id,
    type: "agent",
    position: positions.get(n.id) ?? { x: 0, y: 0 },
    data: {
      category: n.category,
      label: n.label,
      eventCount: n.eventCount,
      actorId: n.actorId,
      selectedOrderId: opts.selectedOrderId,
    },
  }));

  const edges: Edge[] = cleanEdges.map((e) => ({
    id: e.id,
    source: e.source,
    target: e.target,
    animated: true,
    label: `${CATEGORY_LABELS[e.category]} ×${e.count}`,
    labelStyle: { fill: "#1f2937", fontWeight: 600, fontSize: 11 },
    labelBgStyle: { fill: "#ffffff", fillOpacity: 0.9 },
    style: { stroke: CATEGORY_COLORS[e.category], strokeWidth: 2.5 },
    data: {
      category: e.category,
      count: e.count,
      lastSummary: e.lastSummary,
      lastType: e.lastType,
    },
  }));

  const edgeCategories = [...new Set(cleanEdges.map((e) => e.category))];

  return { nodes, edges, edgeCategories };
}
