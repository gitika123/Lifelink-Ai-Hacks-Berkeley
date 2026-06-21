/**
 * Order picker. Lists distinct order ids seen in the event stream, most-recent
 * first, and lets the user pick one to drive the per-order replay view.
 */

import { collectOrderIds } from "../lib/classify";
import type { EventEnvelope } from "../types";

export interface OrderSelectorProps {
  events: EventEnvelope[];
  selectedOrderId: string | null;
  onSelect: (orderId: string | null) => void;
}

export function OrderSelector({
  events,
  selectedOrderId,
  onSelect,
}: OrderSelectorProps) {
  const orderIds = collectOrderIds(events);
  return (
    <div className="order-selector" data-testid="order-selector">
      <label className="order-selector__label" htmlFor="order-select">
        Order
      </label>
      <select
        id="order-select"
        className="order-selector__select"
        value={selectedOrderId ?? ""}
        onChange={(e) => onSelect(e.target.value || null)}
        data-testid="order-selector-select"
      >
        <option value="">All orders (mesh)</option>
        {orderIds.map((id) => (
          <option key={id} value={id}>
            {id}
          </option>
        ))}
      </select>
      <span className="order-selector__count">{orderIds.length} orders</span>
    </div>
  );
}
