/**
 * A small canned event stream used by tests and by the dashboard's "demo"
 * fallback when the event API is unreachable. It mirrors the envelope shape
 * produced by Issue 013 (`src/lifelink/events/envelope.py`) and exercises every
 * message category (RFQ / offer / payment / custody / escalation) plus every
 * actor (hospital / center / donor / courier / orchestrator).
 */

import type { EventEnvelope } from "../types";

let counter = 0;
function eid(): string {
  counter += 1;
  return `evt-${counter.toString().padStart(4, "0")}`;
}

function env(
  partial: Partial<EventEnvelope> & Pick<EventEnvelope, "type" | "actor" | "order_id">,
): EventEnvelope {
  return {
    id: partial.id ?? eid(),
    order_id: partial.order_id,
    timestamp: partial.timestamp ?? new Date().toISOString(),
    actor: partial.actor,
    actor_id: partial.actor_id ?? partial.actor,
    type: partial.type,
    summary: partial.summary ?? partial.type,
    amount: partial.amount ?? null,
    tx_hash: partial.tx_hash ?? null,
    payload: partial.payload ?? {},
  };
}

/** A realistic Normal-SLA order lifecycle across the full mesh. */
export const MOCK_EVENTS: EventEnvelope[] = [
  env({
    type: "ORDER_CREATED",
    actor: "hospital",
    actor_id: "hospital-agent",
    order_id: "ORD-LINK-7K3Q",
    summary: "Order created (balance 4 units)",
    payload: { balance: 4, units: 4, blood_type: "O+" },
  }),
  env({
    type: "ALLOCATION_PROPOSED",
    actor: "orchestrator",
    actor_id: "orchestrator",
    order_id: "ORD-LINK-7K3Q",
    summary: "Allocation proposed: 4 units from center-1",
    payload: { center_id: "center-1", units: 4 },
  }),
  env({
    type: "ORDER_ALLOCATED",
    actor: "center",
    actor_id: "center-agent-center-1",
    order_id: "ORD-LINK-7K3Q",
    summary: "Order allocated 4 units from center-1",
    payload: { center_id: "center-1", units: 4 },
  }),
  env({
    type: "DONOR_ACCEPTED",
    actor: "donor",
    actor_id: "donor-agent-donor-2",
    order_id: "ORD-LINK-7K3Q",
    summary: "Donor donor-2 accepted",
    payload: { donor_id: "donor-2" },
  }),
  env({
    type: "UNITS_IN_TESTING",
    actor: "center",
    actor_id: "center-agent-center-1",
    order_id: "ORD-LINK-7K3Q",
    summary: "Units entered testing dwell",
    payload: { center_id: "center-1" },
  }),
  env({
    type: "RESERVE_HEDGE_CREATED",
    actor: "orchestrator",
    actor_id: "orchestrator",
    order_id: "ORD-LINK-7K3Q",
    summary: "Reserve hedge created (equal tested stock held)",
    payload: { center_id: "center-2" },
  }),
  env({
    type: "PAYMENT_AUTHORIZED",
    actor: "orchestrator",
    actor_id: "orchestrator",
    order_id: "ORD-LINK-7K3Q",
    summary: "Payment authorized $1280.00",
    amount: 1280,
    payload: { authorized_amount: 1280, center_id: "center-1" },
  }),
  env({
    type: "CUSTODY_DISPATCH_RECEIVE",
    actor: "courier",
    actor_id: "courier-agent-courier-1",
    order_id: "ORD-LINK-7K3Q",
    summary: "Custody dispatch + receive verified",
    payload: { tx_hash: "0xCUSTODY1" },
    tx_hash: "0xCUSTODY1",
  }),
  env({
    type: "PAYMENT_CAPTURED",
    actor: "orchestrator",
    actor_id: "orchestrator",
    order_id: "ORD-LINK-7K3Q",
    summary: "Payment captured $1280.00",
    amount: 1280,
    payload: { captured: 1280, center_id: "center-1" },
  }),
  env({
    type: "PAYMENT_FINALIZED",
    actor: "orchestrator",
    actor_id: "orchestrator",
    order_id: "ORD-LINK-7K3Q",
    summary: "Payment finalized (verified 4/4)",
    payload: { verified_units: 4, allocation_units: 4 },
  }),
  // A second, emergency order that exercises the escalation category.
  env({
    type: "ORDER_CREATED",
    actor: "hospital",
    actor_id: "hospital-agent",
    order_id: "ORD-LINK-9X1Z",
    summary: "Order created (balance 6 units)",
    payload: { balance: 6, units: 6, mode: "emergency" },
  }),
  env({
    type: "ORDER_ALLOCATED",
    actor: "center",
    actor_id: "center-agent-center-2",
    order_id: "ORD-LINK-9X1Z",
    summary: "Order allocated 4 units from center-2",
    payload: { center_id: "center-2", units: 4 },
  }),
  env({
    type: "SHORTAGE_ESCALATED",
    actor: "orchestrator",
    actor_id: "orchestrator",
    order_id: "ORD-LINK-9X1Z",
    summary: "Shortage escalated (partial fulfillment)",
    payload: { shortfall: 2 },
  }),
];
