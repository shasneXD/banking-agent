# Deployment sequence

This is a build plan for the resources already in the lab. It is not proof that the following resources have been deployed. Your CloudShell currently shows AWS account verification in progress, so code editing can continue locally, while AWS deployment waits for the account to clear.

## Phase A — Write/review in VS Code now

1. Open the extracted ZIP as a folder in VS Code.
2. Review `mcp-server/main.py`; keep `SALESFORCE_MODE=mock`.
3. Run locally with the README steps. This serves Streamable HTTP MCP on port 8000 and health endpoint `/ping`.
4. Keep credentials out of source control.

## Phase B — Salesforce sandbox setup (later)

1. Use a dedicated Salesforce sandbox, not production.
2. Create an OAuth External Client App and configure the client-credentials flow with a dedicated integration user that has read-only access to Case fields required by the MCP tools. Salesforce may require an admin to approve/enable the flow.
3. Store JSON with `login_url`, `client_id`, and `client_secret` in AWS Secrets Manager in `ap-southeast-2`.
4. Attach `iam/runtime-salesforce-secrets-policy.json` (with the exact secret ARN) to the AgentCore Runtime execution role. Keep permissions limited to `secretsmanager:GetSecretValue` for that one secret.
5. Set runtime environment variables: `SALESFORCE_MODE=live`, `SALESFORCE_SECRET_ARN`, and optionally `SALESFORCE_API_VERSION`.
6. Verify the Salesforce integration user can only read the permitted Cases. The server currently exposes only search and exact Case lookup.

## Phase C — Deploy MCP server to AgentCore Runtime

1. Deploy the Python application in `mcp-server/` as an AgentCore Runtime MCP server, using Python 3.10+ and MCP SDK v2 (`mcp>=2.3,<3`).
2. Configure runtime `protocolConfiguration.serverProtocol` as `MCP`; default serving port/path are `8000` and `/mcp`.
3. Configure inbound runtime authentication as IAM. AgentCore Gateway will assume its target role and call the runtime using SigV4 service name `bedrock-agentcore` in `ap-southeast-2`.
4. Grant the Gateway target role permission to invoke only this runtime. Grant the Runtime role permission to read only the Salesforce secret.
5. Once ready, record the Runtime ID and replace placeholders in `gateway/salesforce-mcp-target.json`.
6. Add this as a *second* target in the existing `insurance-implementation-assistant-gateway`. Keep `insurance-demo-tool-target`; the KB remains a separate retrieval resource.
7. Sync the target if required by its MCP listing mode, then verify that exactly the read-only Case tools appear.

The AWS Console/CLI flow can change; when account verification clears, we can follow the current console screen and configure it step by step. Never paste AWS access keys into VS Code or this chat.

## Phase D — Amazon Connect and IVR (separate integration)

1. Create/use a Connect instance and a test phone number only when ready; voice usage may incur charges.
2. Configure call recording, transcription, and Contact Lens analytics under the lab's approved privacy settings. Avoid real customer data in the learning lab.
3. Deliver transcript/context to the agent application through an approved event path. The KB provides documents; the AgentCore Gateway provides Salesforce MCP tools.
4. The assistant returns suggested text and a typed action payload to the agent UI (for example, `START_IVR_VERIFICATION` plus a short-lived correlation ID). The representative clicks it.
5. The application backend validates the action, then starts a Connect contact flow/transfer to the IVR. The IVR performs verification using an approved identity provider; do not treat an LLM response or Lambda demo as authentication.
6. Return the authoritative verification outcome and correlation ID to the support UI. Bind it to the same contact/session and expire it quickly. Do not return OTP/PIN values to the agent.
7. Only after successful verification should a separately authorized workflow expose data/actions permitted by policy. Keep financial or account-changing actions behind explicit human approval and server-side authorization.

The exact Connect contact-flow blocks and secure return/transfer method depend on your Connect instance, agent desktop, and identity provider; none are included or deployed in this starter.
