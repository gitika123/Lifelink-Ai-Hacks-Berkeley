/**
 * Connection status pill. Reflects the SSE client state and shows the API URL
 * the dashboard is pointed at. When disconnected, it makes clear the agents are
 * unaffected (the dashboard is a read-only presentation layer).
 */

import type { ConnectionStatus } from "../types";

export interface ConnectionStatusBadgeProps {
  status: ConnectionStatus;
  apiUrl: string;
}

const META: Record<ConnectionStatus, { label: string; className: string }> = {
  connected: { label: "Live", className: "status--connected" },
  connecting: { label: "Connecting", className: "status--connecting" },
  disconnected: { label: "Disconnected", className: "status--disconnected" },
};

export function ConnectionStatusBadge({
  status,
  apiUrl,
}: ConnectionStatusBadgeProps) {
  const meta = META[status];
  return (
    <div
      className="connection-status"
      data-testid="connection-status"
      data-status={status}
    >
      <span
        className={`connection-status__pill ${meta.className}`}
        data-status={status}
      >
        <span className="connection-status__dot" />
        {meta.label}
      </span>
      <span className="connection-status__url" title={apiUrl}>
        {apiUrl}
      </span>
      {status === "disconnected" && (
        <span className="connection-status__note">
          Agents are unaffected — retrying&hellip;
        </span>
      )}
    </div>
  );
}
