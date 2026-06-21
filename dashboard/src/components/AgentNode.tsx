/**
 * Custom React Flow node for one agent (Hospital / Center / Donor / Courier /
 * Orchestrator). Purely presentational; all data comes from `data` props.
 */

import { memo } from "react";
import { Handle, Position, type NodeProps } from "@xyflow/react";
import type { ActorCategory, DerivedNode } from "../types";

export interface AgentNodeData extends Record<string, unknown> {
  category: ActorCategory;
  label: string;
  eventCount: number;
  actorId: string | null;
  selectedOrderId: string | null;
}

const CATEGORY_META: Record<
  ActorCategory,
  { color: string; icon: string; subtitle: string }
> = {
  hospital: { color: "#0ea5e9", icon: "H", subtitle: "Hospital" },
  center: { color: "#16a34a", icon: "C", subtitle: "Blood center" },
  donor: { color: "#db2777", icon: "D", subtitle: "Donor" },
  courier: { color: "#7c3aed", icon: "→", subtitle: "Courier" },
  orchestrator: { color: "#f59e0b", icon: "O", subtitle: "Orchestrator" },
};

function AgentNodeImpl({ data }: NodeProps) {
  const d = data as unknown as AgentNodeData;
  const meta = CATEGORY_META[d.category];
  return (
    <div
      className="agent-node"
      style={{ borderColor: meta.color }}
      data-testid={`agent-node-${d.label.replace(/\s+/g, "-").toLowerCase()}`}
      data-category={d.category}
      data-event-count={d.eventCount}
    >
      <Handle type="target" position={Position.Left} style={{ opacity: 0 }} />
      <Handle type="target" position={Position.Top} style={{ opacity: 0 }} />
      <div className="agent-node__icon" style={{ background: meta.color }}>
        {meta.icon}
      </div>
      <div className="agent-node__body">
        <div className="agent-node__label">{d.label}</div>
        <div className="agent-node__sub">{meta.subtitle}</div>
        <div className="agent-node__count">{d.eventCount} events</div>
      </div>
      <Handle type="source" position={Position.Right} style={{ opacity: 0 }} />
      <Handle type="source" position={Position.Bottom} style={{ opacity: 0 }} />
    </div>
  );
}

export const AgentNode = memo(AgentNodeImpl);
export { CATEGORY_META as AGENT_CATEGORY_META };
export type { DerivedNode };
