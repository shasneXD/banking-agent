# Banking contact assistant

A representative can use a cited policy suggestion, start a fictional Salesforce/IVR verification, and confirm a simulated debit-card block. The recommended action, representative permission, verification receipt, and block result are independent. Every workflow in the card-action path uses fictional Salesforce results.

## Run the call locally

Requires Python 3.11+ and Node 22.12+ (or Node 24). From the repository root:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
(cd web && npm ci && npm run build)
python -m support.demo
```

Open **http://127.0.0.1:8000**. The fictional caller reports a lost debit card. Read the policy, select **Authenticate**, wait for **Authenticated**, confirm the customer requested the block, and select **Block Card**. **Confirmed** comes from the mock workflow. **New training call** creates a separate session. The local recommendation uses a fixed fictional transcript and policy fixture. Live transcription, search, and synthesis are supplied by Connect in the connected configuration.

```bash
MOCK_VERIFICATION_RESULT=failed python -m support.demo
MOCK_BLOCK_RESULT=failed python -m support.demo
MOCK_BLOCK_RESULT=pending python -m support.demo
```

Run one scenario at a time. The default delay is two seconds and verification expires five minutes after its result becomes available. The simulated bank persists receipts and the application persists request IDs under `.state/`. The demo mints isolated, short-lived training sessions on loopback. In Connect mode, only the signed-in host can issue sessions.

## Follow the code

| Step | Implementation |
| --- | --- |
| Read the live call's assistant output | [Connect reader](support/connect.py) resolves `DescribeContact → WisdomInfo.SessionArn → ListMessages`. It reads the latest assistant text and approved S3 citations, and suppresses blocked or uncited guidance. The Connect orchestration agent owns retrieval. |
| Show guidance and predefined actions | The [JavaScript adapter](web/src/adapter.js) reads the contact-scoped backend API. The [React panel](web/src/main.jsx) maps the reviewed lost-card policy to Authenticate and displays the actions the backend permits. |
| Approve a request | The [API](support/app.py) checks the signed contact/card scope, current Connect assignment, rep permissions, current verification, and explicit confirmation. The [ledger](support/state.py) records an operation ID before dispatch. |
| Start or check a workflow | The [MCP client](support/gateway.py) uses streamable HTTP locally and SigV4 with the dedicated AgentCore Gateway in Connect mode. The [Python target](workflows/server.py) exposes `start_verification`, `workflow_status`, and `block_card`. |
| Reconcile the result | The [mock Salesforce service](workflows/mock_salesforce.py) returns a correlated receipt. A timeout keeps an issued action pending. The panel polls for an authoritative result. Retrying an undelivered request reuses the same ID. |

The existing [Salesforce Case server](mcp-server/main.py) remains available for optional Case lookup. Its live sandbox mode is independent of the fictional action target. The [insurance Lambda](lambda/insurance_demo_tool/lambda_function.py) is a separate example.

See the [AWS setup and Salesforce host contract](docs/DEPLOYMENT.md), [diagram](architecture/architecture.mmd), and [Connect agent instructions](docs/agent-instructions.md).

## Verification

```bash
python -m pip install -r requirements-test.txt
python -m unittest discover -s tests -v
python -m playwright install chromium
python tests/browser_flow.py
```

Build the panel before the browser test. The browser test starts its own API and MCP processes, uses temporary databases, and checks successful and failed outcomes. Set `CHROMIUM_BINARY` to use an existing Chromium executable.
