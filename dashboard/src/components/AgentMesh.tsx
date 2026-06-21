/**
 * The React Flow agent-mesh graph. Renders one node per agent and animated,
 * color-coded edges per message category. Purely a projection of the events
 * passed in — no fetching here (the dashboard feeds it).
 *
 * The node/edge derivation lives in `buildFlowGraph` (pure, unit-tested). This
 * component only renders it and exposes a couple of data attributes so the
 * category mix is queryable in jsdom (where React Flow does not paint edges).
 */

import { useMemo } from "react";
import {
  Background,
  Controls,
  ReactFlow,
  type Edge,
  type Node,
  type NodeTypes,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";

import { AgentNode } from "./AgentNode";
import { buildFlowGraph } from "../lib/buildFlowGraph";
import type { EventEnvelope, MessageCategory } from "../types";

export interface AgentMeshProps {
  events: EventEnvelope[];
  selectedOrderId: string | null;
  /** When true, only events for the selected order drive the graph. */
  filterToSelectedOrder: boolean;
}

const nodeTypes: NodeTypes = { agent: AgentNode };

export function AgentMesh({
  events,
  selectedOrderId,
  filterToSelectedOrder,
}: AgentMeshProps) {
  const { nodes, edges, edgeCategories } = useMemo(
    () => buildFlowGraph(events, { selectedOrderId, filterToSelectedOrder }),
    [events, selectedOrderId, filterToSelectedOrder],
  );

  const categoryAttr = edgeCategories.join(",") as MessageCategory | string;

  return (
    <div
      className="agent-mesh"
      data-testid="agent-mesh"
      data-node-count={nodes.length}
      data-edge-count={edges.length}
      data-edge-categories={categoryAttr}
    >
      <ReactFlow
        nodes={nodes as Node[]}
        edges={edges as Edge[]}
        nodeTypes={nodeTypes}
        fitView
        fitViewOptions={{ padding: 0.2 }}
        nodesDraggable
        proOptions={{ hideAttribution: true }}
      >
        <Background gap={20} color="#e5e7eb" />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}
