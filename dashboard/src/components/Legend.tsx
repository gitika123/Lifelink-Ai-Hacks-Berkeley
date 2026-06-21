/**
 * Color legend for the animated message edges (RFQ / offer / payment / custody
 * / escalation) and the agent node icons.
 */

import { CATEGORY_COLORS, CATEGORY_LABELS } from "../lib/classify";
import { AGENT_CATEGORY_META } from "./AgentNode";
import type { ActorCategory, MessageCategory } from "../types";

const EDGE_CATEGORIES: MessageCategory[] = [
  "rfq",
  "offer",
  "payment",
  "custody",
  "escalation",
];

const ACTOR_ORDER: ActorCategory[] = [
  "hospital",
  "orchestrator",
  "center",
  "donor",
  "courier",
];

export function Legend() {
  return (
    <div className="legend" data-testid="legend">
      <div className="legend__group">
        <span className="legend__title">Messages</span>
        {EDGE_CATEGORIES.map((c) => (
          <span className="legend__item" key={c}>
            <span
              className="legend__swatch"
              style={{ background: CATEGORY_COLORS[c] }}
            />
            {CATEGORY_LABELS[c]}
          </span>
        ))}
      </div>
      <div className="legend__group">
        <span className="legend__title">Agents</span>
        {ACTOR_ORDER.map((a) => (
          <span className="legend__item" key={a}>
            <span
              className="legend__swatch"
              style={{ background: AGENT_CATEGORY_META[a].color }}
            >
              {AGENT_CATEGORY_META[a].icon}
            </span>
            {AGENT_CATEGORY_META[a].subtitle}
          </span>
        ))}
      </div>
    </div>
  );
}
