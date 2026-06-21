/**
 * Top-level dashboard layout: header (status + order selector + legend), the
 * React Flow agent mesh, and the per-order replay timeline.
 */

import { useState } from "react";
import { EVENT_API_URL } from "../config";
import { useEventStream } from "../hooks/useEventStream";
import { AgentMesh } from "./AgentMesh";
import { ConnectionStatusBadge } from "./ConnectionStatus";
import { Legend } from "./Legend";
import { OrderSelector } from "./OrderSelector";
import { OrderTimeline } from "./OrderTimeline";

export interface DashboardProps {
  /** Override the API URL (tests / storybook). */
  apiUrl?: string;
  /** Inject EventSource / fetch (tests). */
  EventSourceCtor?: typeof EventSource;
  fetchImpl?: typeof fetch;
}

export function Dashboard({
  apiUrl = EVENT_API_URL,
  EventSourceCtor,
  fetchImpl,
}: DashboardProps) {
  const [selectedOrderId, setSelectedOrderId] = useState<string | null>(null);
  const { events, status } = useEventStream({
    apiUrl,
    EventSourceCtor,
    fetchImpl,
  });

  return (
    <div className="dashboard" data-testid="dashboard">
      <header className="dashboard__header">
        <div className="dashboard__brand">
          <span className="dashboard__title">LifeLink Agent Mesh</span>
          <span className="dashboard__subtitle">
            Read-only view of the multi-agent blood-supply network
          </span>
        </div>
        <ConnectionStatusBadge status={status} apiUrl={apiUrl} />
        <OrderSelector
          events={events}
          selectedOrderId={selectedOrderId}
          onSelect={setSelectedOrderId}
        />
        <Legend />
      </header>

      <main className="dashboard__main">
        <AgentMesh
          events={events}
          selectedOrderId={selectedOrderId}
          filterToSelectedOrder={false}
        />
        <aside className="dashboard__aside">
          <OrderTimeline events={events} orderId={selectedOrderId} />
        </aside>
      </main>
    </div>
  );
}
