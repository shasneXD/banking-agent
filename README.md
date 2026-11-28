# Banking contact assistant

A representative helps a fictional caller with a card block, account block, phone number change, or email address change. Card cancellation requests use the same Block Card workflow. React displays a cited policy recommendation. The Python backend enables the matching action after the mock IVR verifies the same contact and representative. The representative confirms and submits the request, then React displays the workflow's actual status.

## Run the simulated call

Use Python 3.11+ and Node 22.12+. From the repository root, run:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm --prefix web ci
npm --prefix web run build
SUPPORT_KNOWLEDGE_MODE=local GATEWAY_URL='' .venv/bin/python -m support.demo
```

Open [the rep desktop](http://127.0.0.1:8000). Use fictional transcripts. The launcher starts the Python API and the loopback MCP server. The operation ledger and mock receipts are persisted under `.state/`.

If the demo is already running, open the rep desktop directly. A second demo can use free ports such as these:

```bash
SUPPORT_KNOWLEDGE_MODE=local GATEWAY_URL='' SUPPORT_PORT=8001 MCP_PORT=8101 .venv/bin/python -m support.demo
```

Open [the second rep desktop](http://127.0.0.1:8001).

Type or paste a fictional request in **Simulated caller transcript**, then select **Start simulated contact**. Each contact can submit one policy-matched action.

| Scenario | Sample request | Action |
| --- | --- | --- |
| [Lost or stolen debit card](policies/lost-debit-card.md) | “My debit card was stolen on the train this morning.” | **Block Card** |
| [Credit card cancellation](policies/lost-debit-card.md) | “I want to cancel my credit card.” | **Block Card** |
| [Suspicious account activity](policies/block-account.md) | “Please freeze my bank account. I don't recognize a transfer.” | **Block Account** |
| [Phone number change](policies/change-phone-number.md) | “Please update the phone number on my account.” | **Change Phone Number** uses `+1 202-555-0148`. |
| [Email address change](policies/change-email-address.md) | “I need to change the email address on my account.” | **Change Email Address** uses `updated-contact@example.com`. |

| Step | What you see |
| --- | --- |
| Select **Start simulated contact** | A cited policy and its matching action. The action starts disabled. An unmatched or ambiguous transcript offers no mutation action. |
| Select **Authenticate** | **Pending**, then **Authenticated** after the matching mock IVR result. **Next step after verification** shows the exact instruction from the matching policy, labelled **Mocked Bedrock response**. A failed or expired verification hides the instruction and keeps the action unavailable. |
| Check the confirmation box and select the action | The action is **Pending** until the workflow reports **Confirmed** or **Failed**. A confirmed action includes its receipt ID. A transport timeout leaves the outcome pending until it can be reconciled. |
| Select **New training call** | A fresh contact for another scenario. |
| Send a mutation request before verification through the API | HTTP 409. The request never reaches the workflow. |

To exercise other mock outcomes, stop the running demo and start it with one of these settings.

```bash
export SUPPORT_KNOWLEDGE_MODE=local GATEWAY_URL=''
MOCK_VERIFICATION_RESULT=failed .venv/bin/python -m support.demo
MOCK_BLOCK_RESULT=failed .venv/bin/python -m support.demo
MOCK_BLOCK_RESULT=pending .venv/bin/python -m support.demo
MOCK_ACTION_RESULT=failed .venv/bin/python -m support.demo
MOCK_ACTION_RESULT=pending .venv/bin/python -m support.demo
```

`MOCK_BLOCK_RESULT` controls card blocks. `MOCK_ACTION_RESULT` controls the other three procedures. The React app, Python API, SQLite ledgers, and local MCP transport run for real. The caller, IVR, Salesforce data, and banking effects are simulated. The [Sydney inventory and deployment notes](docs/DEPLOYMENT.md) record the AWS probe and deployment status. The [service boundary diagram](architecture/architecture.mmd) lists the data passed at each hop.

For live policy retrieval and model tool selection, use the [live Bedrock configuration](docs/DEPLOYMENT.md#live-bedrock-with-local-mcp). If AWS rejects a request, the API reports a service failure.

## Verify

```bash
.venv/bin/python -m pip install -r requirements-test.txt
.venv/bin/python -m unittest discover -s tests -v
npm --prefix web run build
.venv/bin/python -m playwright install chromium
.venv/bin/python tests/browser_flow.py
```

The browser test starts separate API and MCP processes with temporary databases. Set `CHROMIUM_BINARY` to the executable path to use an existing Chromium or Chrome installation.
