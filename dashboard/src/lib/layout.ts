/**
 * Deterministic layout for the agent mesh. We use fixed positions for the
 * canonical singletons and a stacked grid for the (potentially many) center and
 * donor nodes, so the graph is stable across renders (no flapping layout).
 */

import type { DerivedEdge, DerivedNode } from "../types";
import {
  NODE_COURIER,
  NODE_HOSPITAL,
  NODE_ORCHESTRATOR,
} from "./classify";

export interface XY {
  x: number;
  y: number;
}

const BASE: Record<string, XY> = {
  [NODE_HOSPITAL]: { x: 40, y: 200 },
  [NODE_ORCHESTRATOR]: { x: 420, y: 220 },
  [NODE_COURIER]: { x: 420, y: 460 },
};

const CENTER_X = 820;
const CENTER_START_Y = 40;
const CENTER_GAP_Y = 150;

const DONOR_X = 40;
const DONOR_START_Y = 460;
const DONOR_GAP_X = 220;

/** Assign a stable position to every node. */
export function layoutNodes(nodes: DerivedNode[]): Map<string, XY> {
  const positions = new Map<string, XY>();
  for (const [id, xy] of Object.entries(BASE)) positions.set(id, xy);

  const centers = nodes
    .filter((n) => n.category === "center")
    .sort((a, b) => a.id.localeCompare(b.id));
  centers.forEach((n, i) => {
    positions.set(n.id, {
      x: CENTER_X,
      y: CENTER_START_Y + i * CENTER_GAP_Y,
    });
  });

  const donors = nodes
    .filter((n) => n.category === "donor")
    .sort((a, b) => a.id.localeCompare(b.id));
  donors.forEach((n, i) => {
    positions.set(n.id, {
      x: DONOR_START_Y + i * DONOR_GAP_X,
      y: DONOR_X,
    });
  });

  // Any unexpected node: park it under the orchestrator.
  for (const n of nodes) {
    if (!positions.has(n.id)) {
      positions.set(n.id, { x: 420, y: 600 });
    }
  }
  return positions;
}

/** Edges that would draw a self-loop (source === target) are dropped. */
export function dropSelfLoops(edges: DerivedEdge[]): DerivedEdge[] {
  return edges.filter((e) => e.source !== e.target);
}
