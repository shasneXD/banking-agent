// The host supplies a short-lived token for one assigned contact. No AWS credentials in React.
export function contactApi(getToken) {
  return async function request(path, body, signal) {
    const token = await getToken();
    const response = await fetch('/api/contact' + path, {
      method: body === undefined ? 'GET' : 'POST', signal, cache: 'no-store',
      headers: {Authorization: 'Bearer ' + token, 'Content-Type': 'application/json'},
      body: body === undefined ? undefined : JSON.stringify(body),
    });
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
