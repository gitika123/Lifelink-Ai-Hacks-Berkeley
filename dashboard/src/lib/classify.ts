/**
 * Pure, deterministic derivation of graph nodes + edges from event envelopes.
 *
 * The Issue 013 envelope gives us the *actor* that produced each event, but not
 * an explicit (from, to) message pair. To draw an animated, color-coded mesh we
 * map each event type to a category-level edge rule (source actor -> target
 * actor + message category), then resolve the category to a *concrete* node id
 * using the event's `actor_id` and payload (`center_id` / `donor_id`).
 *
 * This module is pure: it has no I/O and is the unit under test for "rendering
 * nodes/edges from a mock event stream".
 */

import type {
  ActorCategory,
  DerivedEdge,
  DerivedNode,
  EventEnvelope,
  MessageCategory,
  NodeId,
} from "../types";

// ---------------------------------------------------------------------------
// Message category + edge rules
// ---------------------------------------------------------------------------

export const CATEGORY_COLORS: Record<MessageCategory, string> = {
  rfq: "#2563eb", // blue
  offer: "#16a34a", // green
  payment: "#d4a017", // gold
  custody: "#7c3aed", // purple
  escalation: "#dc2626", // red
};

export const CATEGORY_LABELS: Record<MessageCategory, string> = {
  rfq: "RFQ",
  offer: "Offer",
  payment: "Payment",
  custody: "Custody",
  escalation: "Escalation",
};

interface EdgeRule {
  source: ActorCategory;
  target: ActorCategory;
  category: MessageCategory;
}

/**
 * Event type -> category-level edge. Keys are the event types emitted by the
 * agent path (see `build_summary` in envelope.py). Unknown types fall back to a
 * sensible default edge (see `defaultEdgeRule`).
 */
const EDGE_RULES: Record<string, EdgeRule> = {
  ORDER_CREATED: { source: "hospital", target: "orchestrator", category: "rfq" },
  ORDER_FULFILLED_FROM_STOCK: {
    source: "orchestrator",
    target: "hospital",
    category: "offer",
  },
  ALLOCATION_PROPOSED: {
    source: "orchestrator",
    target: "center",
    category: "rfq",
  },
  ORDER_ALLOCATED: { source: "center", target: "orchestrator", category: "offer" },
  DONOR_ACCEPTED: { source: "donor", target: "orchestrator", category: "offer" },
  UNITS_IN_TESTING: { source: "center", target: "orchestrator", category: "offer" },
  RESERVE_HEDGE_CREATED: {
    source: "orchestrator",
    target: "center",
    category: "offer",
  },
  RESERVE_RESOLVED: {
    source: "orchestrator",
    target: "center",
    category: "offer",
  },
  PAYMENT_AUTHORIZED: {
    source: "orchestrator",
    target: "center",
    category: "payment",
  },
  PAYMENT_CAPTURED: {
    source: "orchestrator",
    target: "center",
    category: "payment",
  },
  PAYMENT_CANCELLED: {
    source: "orchestrator",
    target: "center",
    category: "payment",
  },
  PAYMENT_FINALIZED: {
    source: "orchestrator",
    target: "hospital",
    category: "payment",
  },
  CUSTODY_DISPATCH_RECEIVE: {
    source: "courier",
    target: "hospital",
    category: "custody",
  },
  SHORTAGE_ESCALATED: {
    source: "orchestrator",
    target: "hospital",
    category: "escalation",
  },
};

function defaultEdgeRule(event: EventEnvelope): EdgeRule {
  // For unknown event types, draw from the producing actor toward the
  // orchestrator (or back to the hospital if the orchestrator produced it).
  const source = event.actor;
  const target: ActorCategory =
    source === "orchestrator" ? "hospital" : "orchestrator";
  return { source, target, category: "offer" };
}

export function classifyMessage(event: EventEnvelope): MessageCategory {
  return (EDGE_RULES[event.type] ?? defaultEdgeRule(event)).category;
}

// ---------------------------------------------------------------------------
// Node id normalization + resolution
// ---------------------------------------------------------------------------

/** Singleton node ids — one hospital, one orchestrator, one courier. */
export const NODE_HOSPITAL = "hospital";
export const NODE_ORCHESTRATOR = "orchestrator";
export const NODE_COURIER = "courier";

/** Default center/donor nodes shown so the mesh always looks complete. */
export const DEFAULT_CENTER_IDS = ["center-1", "center-2", "center-3"];
export const DEFAULT_DONOR_IDS = ["donor-1"];

/**
 * Normalize a raw actor id / payload id into a stable node id.
 * `center-agent-center-1` -> `center-1`; `donor-agent-donor-2` -> `donor-2`;
 * bare ids like `center-2` pass through.
 */
export function normalizeInstanceId(category: ActorCategory, raw: string): NodeId {
  if (!raw) return "";
  const lower = raw.toLowerCase();
  // Strip common agent-path prefixes.
  const stripped = lower
    .replace(/^center-agent-?/, "")
    .replace(/^donor-agent-?/, "")
    .replace(/^hospital-agent-?/, "")
    .replace(/^orchestrator-agent-?/, "")
    .replace(/^courier-agent-?/, "");
  const id = stripped || lower;
  // Ensure the id carries its category prefix so it cannot collide across
  // categories (e.g. a donor id of "2" becomes "donor-2").
  if (category === "center" && !id.startsWith("center")) return `center-${id}`;
  if (category === "donor" && !id.startsWith("donor")) return `donor-${id}`;
  return id;
}

/** Human-readable label for a node id + category. */
export function nodeLabel(category: ActorCategory, id: NodeId): string {
  switch (category) {
    case "hospital":
      return "Hospital";
    case "orchestrator":
      return "Orchestrator";
    case "courier":
      return "Courier";
    case "center": {
      const suffix = id.replace(/^center-/, "");
      return suffix ? `Center ${suffix}` : "Center";
    }
    case "donor": {
      const suffix = id.replace(/^donor-/, "");
      return suffix ? `Donor ${suffix}` : "Donor";
    }
  }
}

/** Resolve a category-level actor to a concrete node id for a given event. */
function resolveNodeId(
  category: ActorCategory,
  event: EventEnvelope,
): NodeId {
  switch (category) {
    case "hospital":
      return NODE_HOSPITAL;
    case "orchestrator":
      return NODE_ORCHESTRATOR;
    case "courier":
      return NODE_COURIER;
    case "center": {
      const raw =
        (event.payload?.center_id as string | undefined) ??
        (event.actor === "center" ? event.actor_id : "");
      const id = raw ? normalizeInstanceId("center", raw) : "";
      return id || DEFAULT_CENTER_IDS[0];
    }
    case "donor": {
      const raw =
        (event.payload?.donor_id as string | undefined) ??
        (event.actor === "donor" ? event.actor_id : "");
      const id = raw ? normalizeInstanceId("donor", raw) : "";
      return id || DEFAULT_DONOR_IDS[0];
    }
  }
}

export interface DerivedEdgeSeed {
  source: NodeId;
  target: NodeId;
  category: MessageCategory;
}

/** Derive a concrete edge (source/target node ids + category) from one event. */
export function deriveEdge(event: EventEnvelope): DerivedEdgeSeed {
  const rule = EDGE_RULES[event.type] ?? defaultEdgeRule(event);
  return {
    source: resolveNodeId(rule.source, event),
    target: resolveNodeId(rule.target, event),
    category: rule.category,
  };
}

// ---------------------------------------------------------------------------
// Aggregation: events -> nodes + edges
// ---------------------------------------------------------------------------

export interface MeshState {
  nodes: DerivedNode[];
  edges: DerivedEdge[];
}

/** Node ids that always exist so the mesh renders a complete topology. */
function baselineNodeIds(): NodeId[] {
  return [
    NODE_HOSPITAL,
    NODE_ORCHESTRATOR,
    NODE_COURIER,
    ...DEFAULT_CENTER_IDS,
    ...DEFAULT_DONOR_IDS,
  ];
}

function categoryForNodeId(id: NodeId): ActorCategory {
  if (id === NODE_HOSPITAL) return "hospital";
  if (id === NODE_ORCHESTRATOR) return "orchestrator";
  if (id === NODE_COURIER) return "courier";
  if (id.startsWith("center")) return "center";
  if (id.startsWith("donor")) return "donor";
  return "orchestrator";
}

/**
 * Build the full mesh (nodes + aggregated edges) from a list of events.
 * Idempotent: passing the same events twice yields the same state.
 */
export function buildMesh(events: Iterable<EventEnvelope>): MeshState {
  const nodeEventCounts = new Map<NodeId, number>();
  const nodeActorIds = new Map<NodeId, string | null>();
  const edges = new Map<string, DerivedEdge>();

  // Seed baseline nodes so the graph is never empty.
  for (const id of baselineNodeIds()) {
    nodeEventCounts.set(id, 0);
    nodeActorIds.set(id, null);
  }

  for (const event of events) {
    const seed = deriveEdge(event);
    for (const id of [seed.source, seed.target]) {
      nodeEventCounts.set(id, (nodeEventCounts.get(id) ?? 0) + 1);
    }
    // Record the producing actor id on its own node for tooltips.
    if (event.actor === categoryForNodeId(seed.source)) {
      const prev = nodeActorIds.get(seed.source) ?? null;
      nodeActorIds.set(seed.source, event.actor_id || prev);
    }

    const edgeId = `${seed.source}->${seed.target}:${seed.category}`;
    const existing = edges.get(edgeId);
    if (existing) {
      existing.count += 1;
      existing.lastTimestamp = event.timestamp ?? existing.lastTimestamp;
      existing.lastType = event.type;
      existing.lastSummary = event.summary;
    } else {
      edges.set(edgeId, {
        id: edgeId,
        source: seed.source,
        target: seed.target,
        category: seed.category,
        count: 1,
        lastTimestamp: event.timestamp ?? null,
        lastType: event.type,
        lastSummary: event.summary,
      });
    }
  }

  const nodes: DerivedNode[] = [...nodeEventCounts.entries()].map(([id, count]) => {
    const category = categoryForNodeId(id);
    return {
      id,
      category,
      label: nodeLabel(category, id),
      actorId: nodeActorIds.get(id) ?? null,
      eventCount: count,
    };
  });

  return { nodes, edges: [...edges.values()] };
}

/** Distinct order ids seen in the event list, most-recently-active first. */
export function collectOrderIds(events: Iterable<EventEnvelope>): string[] {
  const lastSeen = new Map<string, number>();
  for (const e of events) {
    if (!e.order_id) continue;
    const ts = e.timestamp ? Date.parse(e.timestamp) : 0;
    lastSeen.set(e.order_id, Math.max(lastSeen.get(e.order_id) ?? 0, ts || 0));
  }
  return [...lastSeen.entries()]
    .sort((a, b) => b[1] - a[1])
    .map(([id]) => id);
}

/** Events for one order, oldest-first (stable by timestamp then id). */
export function eventsForOrder(
  events: Iterable<EventEnvelope>,
  orderId: string,
): EventEnvelope[] {
  return [...events]
    .filter((e) => e.order_id === orderId)
    .sort((a, b) => compareEventOrder(a, b));
}

export function compareEventOrder(a: EventEnvelope, b: EventEnvelope): number {
  const ta = a.timestamp ? Date.parse(a.timestamp) : 0;
  const tb = b.timestamp ? Date.parse(b.timestamp) : 0;
  if (ta !== tb) return ta - tb;
  return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
}
