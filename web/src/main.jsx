import React, {useEffect, useMemo, useRef, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {contactApi, showVerify} from './adapter.js';
import './style.css';

const labels = {
  not_started: 'Not started', pending: 'Pending', authenticated: 'Authenticated',
  failed: 'Failed', expired: 'Expired', confirmed: 'Confirmed',
};

function Panel({session, demo, newCall}) {
  const api = useMemo(() => contactApi(session.getToken), [session]);
  const [state, setState] = useState(null);
  const [guidance, setGuidance] = useState(null);
  const [guidanceError, setGuidanceError] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const generation = useRef(0);
  const posting = useRef(false);

  useEffect(() => {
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
  }, [api, session]);

  useEffect(() => {
    const controller = new AbortController();
    let timer;
    async function pollGuidance() {
      try {
        const result = await api('/guidance', undefined, controller.signal);
        if (result.contact_id !== session.contactId) throw new Error('The active contact changed');
        if (!controller.signal.aborted) { setGuidance(result.guidance); setGuidanceError(''); }
      } catch (e) {
        if (!controller.signal.aborted) { setGuidance(null); setGuidanceError(e.message); }
      } finally {
        if (!controller.signal.aborted && !demo) timer = setTimeout(pollGuidance, 5000);
      }
    }
    pollGuidance();
    return () => { clearTimeout(timer); controller.abort(); };
  }, [api, session, demo]);

  useEffect(() => { setConfirmed(false); }, [state?.verification_id, state?.verification]);

  async function submit(action) {
    if (posting.current || !state?.allowed_actions.includes(action)) return;
    posting.current = true; generation.current++; setBusy(true); setError('');
    try {
      const next = await api('/actions', {
        action, contact_id: session.contactId, card_ref: state.card_ref,
        verification_id: state.verification_id, confirmed: action === 'BLOCK_CARD' && confirmed,
      });
      if (next.contact_id !== session.contactId) throw new Error('The active contact changed');
      setState(next); setConfirmed(false);
    } catch (e) {
      setError(e.message); setState(null);
    } finally {
      posting.current = false; generation.current++; setBusy(false);
    }
  }

  const can = action => !busy && state?.allowed_actions.includes(action);
  const retry = action => state?.retry_delivery.includes(action);
  return <main><header><div className="brand"><span className="mark">≋</span> Banking support</div>
    <span className="mode">{demo ? 'Training call' : 'Connect call'} · Mock Salesforce</span></header>
    <section className="heading"><div><h1>Call workspace</h1>
      <p className="contact">Contact {session.contactId}</p></div>
      {demo && <button className="secondary" onClick={newCall} disabled={busy}>New training call</button>}</section>
    {demo && <section className="caller"><h2>Caller</h2><blockquote>“I lost my debit card. Please block it.”</blockquote></section>}
    <div className="columns"><section><h2>Policy guidance</h2>
      <p>{guidance?.text || guidanceError || 'Waiting for cited guidance for this contact…'}</p>
      {guidance?.sources.map((s,i) => <small key={i}>{s}</small>)}</section>
    <section><h2>Representative actions</h2>
      {state && <><small>Card reference · {state.card_ref}</small>
        <div className="row"><h3>Caller verification</h3><span role="status">{labels[state.verification]}</span></div>
        {showVerify(state, guidance) && <button disabled={!can('START_IVR')} onClick={() => submit('START_IVR')}>
          {retry('START_IVR') ? 'Retry verification delivery' : 'Authenticate'}</button>}
        <div className="row"><h3>Card block</h3><span role="status">{labels[state.block]}</span></div>
        {state.block === 'confirmed' ? <p>The simulated bank workflow confirmed the block.</p> :
          <><label><input type="checkbox" disabled={!can('BLOCK_CARD')} checked={confirmed}
               onChange={e => setConfirmed(e.target.checked)}/> Customer confirmed this card should be blocked</label>
            <button disabled={!can('BLOCK_CARD') || !confirmed} onClick={() => submit('BLOCK_CARD')}>
              {retry('BLOCK_CARD') ? 'Retry block delivery' : 'Block Card'}</button></>}
        {!state.workflow_reachable && <p role="status">Waiting for the workflow service to confirm its status.</p>}
      </>}
      {!state && !error && <p>Checking contact permissions…</p>}
      {error && <p role="alert">{error}</p>}
    </section></div></main>;
}

const root = createRoot(document.querySelector('#root'));
let revision = 0;
function mount(session, demo = false) {
  if (typeof session?.contactId !== 'string' || typeof session.getToken !== 'function') throw new Error('Invalid host session');
  root.render(<Panel key={++revision} session={session} demo={demo} newCall={() => training(true)}/>);
}
function close() { revision++; root.render(<main><h1>Waiting for an assigned call</h1></main>); }

async function training(fresh = false) {
  let saved;
  try { saved = JSON.parse(sessionStorage.getItem('training-contact')); } catch {}
  if (saved && !fresh) {
    const valid = await fetch('/api/contact', {headers: {Authorization: 'Bearer ' + saved.token}});
    if (!valid.ok) saved = null;
  }
  if (!saved || fresh) {
    const response = await fetch('/api/demo/contact', {method: 'POST'});
    if (!response.ok) throw new Error('Unable to open a training call');
    saved = await response.json();
    sessionStorage.setItem('training-contact', JSON.stringify(saved));
  }
  mount({contactId: saved.contact_id, getToken: () => saved.token}, true);
}

async function boot() {
  const {mode, host_origin: hostOrigin} = await (await fetch('/api/config')).json();
  if (mode === 'demo') return training();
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
