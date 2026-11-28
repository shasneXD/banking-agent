# Amazon Connect and IVR integration notes

This is a design checklist, not an exported Connect contact-flow definition. No Connect instance or flow has been provisioned by this starter.

## Call and transcript path

- Amazon Connect manages the voice contact.
- Configure recording, Amazon Transcribe, and Contact Lens only after reviewing privacy, consent, retention, and access requirements for the lab.
- Pass transcript segments and contact/session identifiers to the support application through a controlled integration. Minimize data and redact authentication secrets.

## Agent action to IVR

- The assistant may return a typed suggestion such as `START_IVR_VERIFICATION`; it does not execute it.
- The authenticated support representative clicks the action in the customer-support UI.
- A backend validates representative permissions, contact ID, action, replay/expiry, and idempotency before invoking the appropriate Connect contact-flow operation.
- The IVR verifies through an approved identity provider. Do not ask an LLM or demo Lambda to verify a caller. Never send OTP/PIN values to transcripts, the model, or the agent UI.
- Return only the verification outcome, timestamp, method category, and correlation ID needed by the support workflow. Bind it to the original call/session and expire it.

The specific Connect API/action and how the original agent desktop resumes depend on how the future support UI is integrated. Validate this against the chosen Connect flow and agent workspace before production use.
