/**
 * Stable types mirroring the Issue 013 event envelope
 * (src/lifelink/events/envelope.py). The dashboard only ever reads, so these
 * are a pure, documented projection of the server-side `EventEnvelope.to_dict`.
 */

/** The five UI actor categories produced by `classify_actor` in envelope.py. */
export type ActorCategory =
  | "hospital"
  | "center"
  | "donor"
  | "courier"
  | "orchestrator";

/**
 * Message categories used to color-code animated edges, per Issue 014:
 * RFQ=blue, offer=green, payment=gold, custody=purple, escalation=red.
 */
export type MessageCategory =
  | "rfq"
  | "offer"
  | "payment"
  | "custody"
  | "escalation";

/** Shape of one event as returned by `/events` and `/events/stream`. */
export interface EventEnvelope {
  id: string;
  order_id: string;
  timestamp: string | null;
  actor: ActorCategory;
  /** Raw actor id from the log (e.g. `donor-agent-donor-2`). */
  actor_id: string;
  /** Event type (e.g. `ORDER_CREATED`, `PAYMENT_CAPTURED`). */
  type: string;
  summary: string;
  amount: number | null;
  tx_hash: string | null;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  payload: Record<string, any>;
}

export type ConnectionStatus =
  | "connecting"
  | "connected"
  | "disconnected";

/** A concrete node id in the React Flow graph (singleton or specific instance). */
export type NodeId = string;

/** Derived edge between two concrete node ids, aggregated per category. */
export interface DerivedEdge {
  /** Stable key: `${source}->${target}:${category}`. */
  id: string;
  source: NodeId;
  target: NodeId;
  category: MessageCategory;
  /** Number of events that mapped to this edge. */
  count: number;
  /** Timestamp of the most recent event on this edge. */
  lastTimestamp: string | null;
  /** Last event type on this edge (for tooltips). */
  lastType: string;
  /** Last human-readable summary (for tooltips). */
  lastSummary: string;
}

/** Derived node in the React Flow graph. */
export interface DerivedNode {
  id: NodeId;
  category: ActorCategory;
  /** Display label, e.g. "Hospital", "Center 1", "Donor 2". */
  label: string;
  /** Raw actor id this node was discovered from, if any. */
  actorId: string | null;
  /** Number of events produced by this node. */
  eventCount: number;
}
