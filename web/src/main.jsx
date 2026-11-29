import React, {useEffect, useMemo, useRef, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {appendRequestTrace, contactApi, fetchWithTrace, showVerify} from './adapter.js';
import {RequestTrace} from './RequestTrace.jsx';
import './style.css';

const trainingKey = 'training-contact';
let trainingKnowledgeMode;
const labels = {
  not_started: 'Not started', pending: 'Pending', authenticated: 'Authenticated',
  failed: 'Failed', expired: 'Expired', confirmed: 'Confirmed',
};
function WorkspaceHeader({demo}) {
  const guidanceMode = demo && {local: 'Local policy', bedrock: 'Bedrock policy'}[trainingKnowledgeMode];
  return <header><div className="brand"><span className="mark" aria-hidden="true">≋</span> Banking support</div>
    <span className="mode">{demo ? 'Simulated call' : 'Connect call'}{guidanceMode && ` · ${guidanceMode}`} · Mock Salesforce</span></header>;
}

function TrainingStart({debugTracing, initialTraces}) {
  const [transcript, setTranscript] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [traces, setTraces] = useState(initialTraces);

  async function start(event) {
    event.preventDefault();
    const text = transcript.trim();
    if (busy || !text) return;
    setBusy(true);
    setError('');
    let nextTraces = traces;
    const onTrace = debugTracing ? entry => {
      nextTraces = appendRequestTrace(nextTraces, entry);
      setTraces(nextTraces);
    } : undefined;
    try {
      const response = await fetchWithTrace('/api/demo/contact', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({contact_id: crypto.randomUUID(), transcript: text}),
      }, onTrace);
      if (!response.ok) throw new Error('Unable to start the simulated contact. Try again.');
      const saved = await response.json();
      sessionStorage.setItem(trainingKey, JSON.stringify(saved));
      mountTraining(saved, debugTracing, nextTraces);
    } catch (failure) {
      setError(failure.message);
      setBusy(false);
    }
  }

  return <main><WorkspaceHeader demo />
    <section className="heading"><div><h1>Call workspace</h1>
      <p className="contact" id="transcript-instructions">Type or paste a fictional caller transcript to find the relevant policy guidance.</p></div></section>
    <section className="caller">
      <form className="training-form" onSubmit={start}>
        <label htmlFor="training-transcript">Simulated caller transcript</label>
        <textarea id="training-transcript" aria-describedby="transcript-instructions"
          value={transcript} onChange={event => setTranscript(event.target.value)}
          required maxLength={4000} rows={4} disabled={busy} />
        <button disabled={busy || !transcript.trim()} type="submit">
          {busy ? 'Starting simulated contact…' : 'Start simulated contact'}</button>
        {error && <p role="alert">{error}</p>}
      </form>
    </section>
    {debugTracing && <RequestTrace entries={traces} />}
  </main>;
}

function ProcedureAction({procedure, result, allowed, retry, demo, onSubmit}) {
  const [confirmed, setConfirmed] = useState(false);
  const status = result?.status ?? 'not_started';
  const summary = result?.summary || (!procedure.read_only && status === 'confirmed' && procedure.action === 'BLOCK_CARD'
    ? 'The simulated bank workflow confirmed the block.' : null);
  const receiptLabel = demo || procedure.read_only ? 'Workflow receipt' : 'Block confirmation';
  const retryLabel = demo ? 'Retry action delivery' : 'Retry block delivery';

  return <div role="group" aria-label="Requested action">
    <div className="row"><h3>{procedure.read_only ? 'Recorded action' : procedure.procedure_name}</h3><span role="status">{labels[status]}</span></div>
    {procedure.preview && <p className="action-preview">{procedure.preview}</p>}
    {summary && <p>{summary}</p>}
    {result?.receipt_id && status === 'confirmed' && <small>{receiptLabel} · {result.receipt_id}</small>}
    {!procedure.read_only && status !== 'confirmed' && <>
      <label><input type="checkbox" disabled={!allowed} checked={confirmed}
        onChange={event => setConfirmed(event.target.checked)} /> {procedure.confirmation}</label>
      <button disabled={!allowed || !confirmed} onClick={() => {
        setConfirmed(false);
        void onSubmit(procedure.action, confirmed);
      }}>
        {retry ? retryLabel : procedure.label}
      </button>
    </>}
  </div>;
}

function Panel({session, demo, newCall, debugTracing, initialTraces}) {
  const [traces, setTraces] = useState(initialTraces);
  const api = useMemo(() => contactApi(session.getToken, debugTracing
    ? entry => setTraces(current => appendRequestTrace(current, entry)) : undefined), [session, debugTracing]);
  const [state, setState] = useState(null);
  const [guidance, setGuidance] = useState(null);
  const [guidanceLoaded, setGuidanceLoaded] = useState(false);
  const [guidanceError, setGuidanceError] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);
  const posting = useRef(false);
  const mutationStatus = state?.action_status?.status;
  const verificationStatus = state?.verification;
  const stopStatusPolling = demo && (
    mutationStatus === 'confirmed' || mutationStatus === 'failed' ||
    (mutationStatus !== 'pending' && (verificationStatus === 'failed' || verificationStatus === 'expired'))
  );

  useEffect(() => {
    if (stopStatusPolling) return;
    const controller = new AbortController();
    let timer;
    async function poll() {
      const version = generation.current;
      try {
        if (!posting.current) {
          const next = await api('', undefined, controller.signal);
          if (next.contact_id !== session.contactId) throw new Error('The active contact changed');
          if (!controller.signal.aborted && version === generation.current) {
            setState(next); setError('');
          }
        }
      } catch (e) {
        if (!controller.signal.aborted && version === generation.current) {
          setError(e.message); setState(null);
        }
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(poll, 1700);
      }
    }
    poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [api, session, stopStatusPolling]);

  useEffect(() => {
    const controller = new AbortController();
    let timer;
    async function pollGuidance() {
      try {
        const result = await api('/guidance', undefined, controller.signal);
        if (result.contact_id !== session.contactId) throw new Error('The active contact changed');
        if (!controller.signal.aborted) { setGuidance(result.guidance); setGuidanceLoaded(true); setGuidanceError(''); }
      } catch (e) {
        if (!controller.signal.aborted) { setGuidance(null); setGuidanceError(e.message); }
      } finally {
        if (!controller.signal.aborted && !demo) timer = setTimeout(pollGuidance, 5000);
      }
    }
    pollGuidance();
    return () => { clearTimeout(timer); controller.abort(); };
  }, [api, session, demo]);

  const procedure = state?.procedure;
  const action = procedure?.action;
  const nextStep = state?.next_step;
  const confirmationKey = procedure && JSON.stringify([
    state.card_ref, state.verification_id, state.verification, procedure.action, procedure.procedure_name,
    procedure.label, procedure.confirmation, procedure.preview, procedure.read_only,
  ]);

  async function submit(requestedAction, confirmed = false) {
    const isMutation = requestedAction !== 'START_IVR';
    if (posting.current || !state?.allowed_actions.includes(requestedAction) ||
        (isMutation && (procedure?.read_only || requestedAction !== action || !confirmed))) return;
    posting.current = true; generation.current++; setBusy(true); setError('');
    try {
      const next = await api('/actions', {
        action: requestedAction, contact_id: session.contactId, card_ref: state.card_ref,
        verification_id: state.verification_id, confirmed: isMutation && confirmed,
      });
      if (next.contact_id !== session.contactId) throw new Error('The active contact changed');
      setState(next);
    } catch (e) {
      setError(e.message); setState(null);
    } finally {
      posting.current = false; generation.current++; setBusy(false);
    }
  }

  const can = action => !busy && state?.allowed_actions.includes(action);
  const retry = action => state?.retry_delivery.includes(action);
  return <main><WorkspaceHeader demo={demo} />
    <section className="heading"><div><h1>Call workspace</h1>
      <p className="contact">Contact {session.contactId}</p></div>
      {demo && <button className="secondary" onClick={newCall} disabled={busy}>New training call</button>}</section>
    {demo && <section className="caller"><h2>Simulated caller transcript</h2><blockquote>{session.transcript}</blockquote></section>}
    <div className="columns"><section><h2>Policy guidance</h2>
      <p>{guidance?.text || guidanceError || (demo && guidanceLoaded
        ? 'No approved policy matched this simulated contact.' : 'Waiting for cited guidance for this contact…')}</p>
      {guidance?.source && <small className="guidance-source">{guidance.source}</small>}
      {guidance?.sources?.map((source, index) => <small key={index}>{source}</small>)}
      <div aria-live="polite">
        {nextStep && <div className="verified-next-step" role="region" aria-labelledby="verified-next-step-heading">
          <h3 id="verified-next-step-heading">Next step after verification</h3>
          <p>{nextStep.text}</p>
          <small className="guidance-source">{nextStep.source}</small>
          {nextStep.policy_uri && <small>{nextStep.policy_uri}</small>}
        </div>}
      </div></section>
    <section><h2>Representative actions</h2>
      {state && <>{(!demo || action === 'BLOCK_CARD') && <small>Card reference · {state.card_ref}</small>}
        <div className="row"><h3>Caller verification</h3><span role="status">{labels[state.verification]}</span></div>
        {(demo || showVerify(state, guidance)) && <button disabled={!can('START_IVR')} onClick={() => submit('START_IVR')}>
          {retry('START_IVR') ? 'Retry verification delivery' : 'Authenticate'}</button>}
        {procedure && <ProcedureAction key={confirmationKey} procedure={procedure} result={state.action_status}
          allowed={can(action)} retry={retry(action)} demo={demo} onSubmit={submit} />}
        {!state.workflow_reachable && <p role="status">Waiting for the workflow service to confirm its status.</p>}
      </>}
      {!state && !error && <p>Checking contact permissions…</p>}
      {error && <p role="alert">{error}</p>}
    </section></div>
    {debugTracing && <RequestTrace entries={traces} />}
  </main>;
}

const root = createRoot(document.querySelector('#root'));
let revision = 0;
function mount(session, demo = false, {debugTracing = false, initialTraces = []} = {}) {
  if (typeof session?.contactId !== 'string' || typeof session.getToken !== 'function') throw new Error('Invalid host session');
  root.render(<Panel key={++revision} session={session} demo={demo} newCall={() => newTrainingCall(debugTracing)}
    debugTracing={demo && debugTracing} initialTraces={initialTraces} />);
}
function close() { revision++; root.render(<main><h1>Waiting for an assigned call</h1></main>); }

function newTrainingCall(debugTracing, initialTraces = []) {
  sessionStorage.removeItem(trainingKey);
  root.render(<TrainingStart key={++revision} debugTracing={debugTracing} initialTraces={initialTraces} />);
}

function mountTraining(saved, debugTracing, initialTraces) {
  mount({contactId: saved.contact_id, getToken: () => saved.token, transcript: saved.transcript}, true,
    {debugTracing, initialTraces});
}

async function training(debugTracing) {
  let traces = [];
  let saved;
  try { saved = JSON.parse(sessionStorage.getItem(trainingKey)); } catch {}
  if (saved) {
    const response = await fetchWithTrace('/api/contact',
      {headers: {Authorization: 'Bearer ' + saved.token}, cache: 'no-store'},
      debugTracing ? entry => { traces = appendRequestTrace(traces, entry); } : undefined);
    if (response.ok) return mountTraining(saved, debugTracing, traces);
  }
  newTrainingCall(debugTracing, traces);
}

async function boot() {
  const config = await (await fetch('/api/config')).json();
  const {mode, host_origin: hostOrigin, knowledge_mode: knowledgeMode, debug_tracing: debugTracing} = config;
  if (mode === 'demo') {
    trainingKnowledgeMode = knowledgeMode;
    return training(debugTracing === true);
  }
  // Same-origin, authenticated Salesforce host calls open on assignment and close on disconnect.
  close();
  window.bankingContactPanel = {open: context => mount(context), close};
  if (hostOrigin && window.parent !== window) {
    window.addEventListener('message', event => {
      if (event.source !== window.parent || event.origin !== hostOrigin) return;
      const data = event.data;
      if (data?.type === 'banking-contact-ended') return close();
      if (data?.type === 'banking-contact' && typeof data.contactId === 'string' && typeof data.token === 'string') {
        mount({contactId: data.contactId, getToken: () => data.token});
      }
    });
    window.parent.postMessage({type: 'banking-panel-ready'}, hostOrigin);
  }
  window.dispatchEvent(new Event('banking-panel-ready'));
}
boot().catch(() => root.render(<main><p role="alert">Unable to open the call workspace. Reload to reconnect.</p></main>));
