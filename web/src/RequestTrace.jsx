import React from 'react';

const detailLabels = {
  elapsed_ms: 'Elapsed', tool: 'Tool', target: 'Target', action: 'Action', aws_request_id: 'AWS request ID',
  http_status: 'Stage HTTP', error: 'Error', policy: 'Policy', reranking: 'Reranking',
  count: 'Count', verification: 'Verification', workflow_status: 'Workflow status',
};

function TraceStage({event}) {
  const details = Object.entries(detailLabels).filter(([field]) => event[field] !== undefined);
  return <li>
    <div className="trace-line"><code>{event.stage}</code><span>{event.status}</span></div>
    {details.length > 0 && <dl className="trace-fields">
      {details.map(([field, label]) => <div key={field}>
        <dt>{label}</dt><dd>{field === 'elapsed_ms' ? `${event[field]} ms` : event[field]}</dd>
      </div>)}
    </dl>}
  </li>;
}

export function RequestTrace({entries}) {
  return <details className="request-trace">
    <summary>Request trace</summary>
    {entries.length === 0 ? <p>No requests recorded.</p> :
      <div className="trace-history" role="region" aria-label="Recent requests" tabIndex={0}>
        <ol className="trace-list">
          {[...entries].reverse().map((entry, index) => <li key={entry.requestId ?? index}>
            <div className="trace-line">
              <code>{entry.method} {entry.route}</code>
              <span className={entry.httpStatus === null || entry.httpStatus >= 400 ? 'trace-error' : ''}>
                {entry.httpStatus === null ? 'Connection error' : `HTTP ${entry.httpStatus}`}
              </span>
            </div>
            {entry.requestId && <small>Request ID <code>{entry.requestId}</code></small>}
            {entry.stages.length > 0 && <ol className="trace-stages">
              {entry.stages.map((event, position) => <TraceStage key={position} event={event} />)}
            </ol>}
          </li>)}
        </ol>
      </div>}
  </details>;
}
