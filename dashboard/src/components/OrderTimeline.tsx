/**
 * Per-order event timeline. When an order is selected, the dashboard replays
 * its event timeline: history events are revealed in order, then the view
 * continues live as new events stream in. Each row is color-coded by message
 * category and shows the producing actor + summary.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { CATEGORY_COLORS, CATEGORY_LABELS, classifyMessage } from "../lib/classify";
import { compareEventOrder, eventsForOrder } from "../lib/classify";
import type { EventEnvelope } from "../types";

export interface OrderTimelineProps {
  events: EventEnvelope[];
  orderId: string | null;
  /** When true, animate the replay of historical events one-by-one. */
  replay?: boolean;
}

export function OrderTimeline({ events, orderId, replay = true }: OrderTimelineProps) {
  const ordered = useMemo(
    () => (orderId ? eventsForOrder(events, orderId) : []),
    [events, orderId],
  );

  // Replay state: reveal events progressively, then switch to live tail.
  const [revealed, setRevealed] = useState(0);
  const lastReplayedRef = useRef(0);

  useEffect(() => {
    setRevealed(0);
    lastReplayedRef.current = 0;
  }, [orderId]);

  useEffect(() => {
    if (!orderId || !replay) {
      setRevealed(ordered.length);
      lastReplayedRef.current = ordered.length;
      return;
    }
    // If new events arrived beyond what we've replayed, schedule reveals.
    if (ordered.length <= revealed) return;
    let cancelled = false;
    const startFrom = revealed;
    let i = startFrom;
    const step = () => {
      if (cancelled) return;
      if (i >= ordered.length) return;
      i += 1;
      lastReplayedRef.current = i;
      setRevealed(i);
      if (i < ordered.length) {
        setTimeout(step, 450);
      }
    };
    const t = setTimeout(step, 250);
    return () => {
      cancelled = true;
      clearTimeout(t);
    };
  }, [ordered, orderId, replay, revealed]);

  const shown = replay ? ordered.slice(0, revealed) : ordered;

  if (!orderId) {
    return (
      <div className="order-timeline order-timeline--empty" data-testid="order-timeline-empty">
        Select an order to replay its event timeline.
      </div>
    );
  }

  return (
    <div className="order-timeline" data-testid="order-timeline">
      <div className="order-timeline__head">
        <span>Order {orderId}</span>
        <span className="order-timeline__count">{ordered.length} events</span>
      </div>
      <ol className="order-timeline__list" data-testid="order-timeline-list">
        {shown.map((e) => {
          const category = classifyMessage(e);
          const color = CATEGORY_COLORS[category];
          return (
            <li
              key={e.id}
              className="order-timeline__row"
              data-testid="order-timeline-row"
              data-category={category}
            >
              <span
                className="order-timeline__dot"
                style={{ background: color }}
                aria-label={CATEGORY_LABELS[category]}
              />
              <span className="order-timeline__actor">{e.actor}</span>
              <span className="order-timeline__summary">{e.summary}</span>
              <span className="order-timeline__time">
                {e.timestamp ? new Date(e.timestamp).toLocaleTimeString() : ""}
              </span>
            </li>
          );
        })}
        {shown.length === 0 && (
          <li className="order-timeline__row order-timeline__row--muted">
            No events yet for this order.
          </li>
        )}
      </ol>
    </div>
  );
}

/** Re-exported for tests that want to compare ordering directly. */
export { compareEventOrder };
