const TRACE_LIMIT = 12;
const TRACE_STAGE_LIMIT = 20;
const TRACE_HEADER_LIMIT = 8192;
const TRACE_FIELDS = ['tool', 'target', 'action', 'aws_request_id', 'error', 'reranking', 'verification', 'workflow_status'];

function traceToken(value, length = 128) {
  return typeof value === 'string' && value.length <= length && /^[\w.:+/=-]+$/.test(value) ? value : undefined;
}

function traceStages(header) {
  if (!header || header.length > TRACE_HEADER_LIMIT) return [];
  let values;
  try { values = JSON.parse(header); } catch { return []; }
  if (!Array.isArray(values)) return [];

  return values.slice(-TRACE_STAGE_LIMIT).flatMap((value) => {
    const stage = traceToken(value?.stage);
    const status = traceToken(value?.status);
    if (!stage || !status) return [];
    const event = {stage, status};
    for (const field of TRACE_FIELDS) {
      const token = traceToken(value[field]);
      if (token) event[field] = token;
    }
    if (typeof value.policy === 'string' && value.policy.length <= 320 &&
        /^(?:s3:\/\/)?[\w.-]+(?:\/[\w.-]+)*$/.test(value.policy)) event.policy = value.policy;
    if (Number.isFinite(value.elapsed_ms) && value.elapsed_ms >= 0) event.elapsed_ms = value.elapsed_ms;
    if (Number.isInteger(value.count) && value.count >= 0) event.count = value.count;
    if (Number.isInteger(value.http_status) && value.http_status >= 100 && value.http_status <= 599) {
      event.http_status = value.http_status;
    }
    return [event];
  });
}

export function requestTrace(route, method, response) {
  return {
    route: route.split(/[?#]/, 1)[0],
    method,
    httpStatus: response?.status ?? null,
    requestId: traceToken(response?.headers.get('X-Request-ID')),
    stages: traceStages(response?.headers.get('X-Demo-Trace')),
  };
}

function pollSignature(entry) {
  const stages = entry.stages.map(({elapsed_ms, aws_request_id, ...stage}) => stage);
  return JSON.stringify([entry.httpStatus, stages]);
}

export function appendRequestTrace(entries, entry) {
  const last = entries.at(-1);
  const repeatedPoll = entry.method === 'GET' && entry.route === '/api/contact' &&
    last?.method === entry.method && last.route === entry.route && pollSignature(last) === pollSignature(entry);
  const previous = repeatedPoll ? entries.slice(0, -1) : entries;
  const recent = previous.slice(1 - TRACE_LIMIT);
  const start = previous.find(item => item.method === 'POST' && item.route === '/api/demo/contact' &&
    item.httpStatus >= 200 && item.httpStatus < 300);
  if (start && !recent.includes(start)) {
    recent.shift();
    recent.unshift(start);
  }
  return [...recent, entry];
}

export async function fetchWithTrace(route, options, onTrace) {
  const method = options?.method ?? 'GET';
  let response;
  try {
    response = await fetch(route, options);
  } catch (error) {
    if (!options?.signal?.aborted && error?.name !== 'AbortError') onTrace?.(requestTrace(route, method));
    throw error;
  }
  if (!options?.signal?.aborted) onTrace?.(requestTrace(route, method, response));
  return response;
}

// The host supplies a short-lived token for one assigned contact. No AWS credentials in React.
export function contactApi(getToken, onTrace) {
  return async function request(path, body, signal) {
    const token = await getToken();
    const response = await fetchWithTrace('/api/contact' + path, {
      method: body === undefined ? 'GET' : 'POST', signal, cache: 'no-store',
      headers: {Authorization: 'Bearer ' + token, 'Content-Type': 'application/json'},
      body: body === undefined ? undefined : JSON.stringify(body),
    }, onTrace);
    if (!response.ok) {
      const failure = await response.json().catch(() => null);
      const error = new Error(typeof failure?.detail === 'string' ? failure.detail : 'Contact request failed');
      error.status = response.status;
      throw error;
    }
    return response.json();
  };
}

export function showVerify(state, guidance) {
  return guidance?.suggested_actions?.includes('START_IVR') || state?.verification !== 'not_started';
}
