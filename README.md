# Banking contact assistant

A banking rep-assist demo for four fictional workflows: **Block Card**, **Block Account**, **Change Phone Number**, and **Change Email Address**. Card cancellation requests use the Block Card procedure. The rep submits a simulated caller transcript, reviews cited policy guidance, verifies the caller, and explicitly confirms the action. React displays the status returned by the mock workflow.

## What is deployed

The verified hybrid demo runs the React workspace and FastAPI on your machine and uses two AWS Free-plan projects in Sydney (`ap-southeast-2`). The local-only demo runs from the same repository with checked-in policy fixtures and a Python MCP server on loopback.

| Boundary | Hybrid demo | Local-only demo |
| --- | --- | --- |
| Rep workspace and API | React in the browser, FastAPI on `127.0.0.1:8005`, and a local SQLite request ledger. | Same app and ledger. Default API port `8000`. |
| Approved policies and retrieval | **Sapiens.Bedrock.Probe.** Private S3 holds four fictional Markdown policies and their `.metadata.json` sidecars under `training/`. Managed Bedrock Knowledge Base `LPCYGQ2TER` uses `Retrieve` with managed reranking. FastAPI checks the cited URI and metadata against its reviewed policy files. | FastAPI reads the checked-in `policies/` documents and sidecars. |
| Advisory model | **Sapiens.Bedrock.Probe.** GPT-OSS 20B (`openai.gpt-oss-20b`) via the Bedrock Mantle Responses API can suggest one known action. The screen uses a fixed label for the suggestion. | Uses server-owned fictional policy guidance without inference. |
| Workflow transport and execution | **Sapiens Nova Lite Lab.** IAM-authenticated AgentCore Gateway enforces per-tool Cedar authorization and exposes the `bank-workflows-lambda` MCP target. The Python Lambda function `sapiens-banking-mock-workflows` handles the tools. On-demand DynamoDB table `sapiens-banking-mcp-receipts` stores synthetic workflow records. Lambda logs go to CloudWatch. | Python MCP server on `127.0.0.1:8100` and local SQLite for mock receipts. |
| Caller, verification, Salesforce, and banking effects | Simulated caller transcript, mock IVR, mock Salesforce responses, and fictional card, account, phone, and email changes. | Same simulations. |

AgentCore Runtime hosting for the Python MCP server is **staged**. The Lab's applied Sydney Runtime quota was `0` on November 30, 2026. The verified cloud workflow uses the Gateway's native Lambda target. The current demo uses a simulated call. The optional Amazon Connect integration is unverified in these projects. [Deployment inventory](docs/DEPLOYMENT.md) · [Service boundary diagram](architecture/architecture.mmd)

## How a request flows

1. **Recommend.** React sends the synthetic contact ID and transcript to FastAPI. FastAPI masks recognizable sensitive values before storage or inference and independently matches clear requests to a supported demo procedure. Hybrid mode also requires Bedrock `Retrieve` to return the matching approved S3 URI and metadata that agrees with the reviewed sidecar. The strict model parser can return a read-only action suggestion. FastAPI supplies all displayed policy copy from its reviewed files.
2. **Verify.** Selecting **Authenticate** makes FastAPI check the representative's access and invoke `start_verification` through MCP. The mock IVR must return a positive result for the same contact, representative, and card reference. FastAPI then returns the approved next step and a signed confirmation ID tied to the verification, action, target, and policy copy.
3. **Act.** React sends the stable action ID and signed confirmation ID after explicit confirmation. FastAPI rechecks permissions, contact scope, verification, and confirmation, then commits the reservation and outbox entry in one SQLite transaction. Before dispatch, the worker rechecks the approval, sends the allowlisted MCP tool the reserved operation ID, and reconciles the result. React shows **Pending**, **Confirmed**, **Failed**, or **Review required**. Only a confirmed result exposes a receipt.

Bedrock provides advice. FastAPI owns authorization, action eligibility, and dispatch. The hybrid preview calls Bedrock `Retrieve` and Mantle `/v1/responses`. It makes zero classic Bedrock `InvokeAgent` calls. [Live verification for all four workflows](docs/DEPLOYMENT.md#policy-metadata-for-procedure-controls)

Start with the [React workspace](web/src/main.jsx), [FastAPI routes](support/app.py), and [Bedrock adapter](support/knowledge.py). The [policy sync script](connect/sync_policy.py) uploads the documents and sidecars. The [Gateway adapter](support/gateway.py) sends scoped workflow IDs to the [Lambda mock handlers](lambda/banking_workflows/lambda_function.py).

## Run the local-only demo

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
| Select **Start simulated contact** | A cited policy and its matching action when eligible. The action starts disabled. An unmatched or ambiguous transcript offers no mutation action. Hybrid mode may also show a separate Bedrock suggestion. |
| Select **Authenticate** | **Pending**, then **Authenticated** after the matching mock IVR result. **Next step after verification** shows the instruction labeled **Approved policy**. Failed or expired verification keeps the action unavailable. |
| Check the confirmation box and select the action | The action is **Pending** until the workflow confirms or fails it. An unresolved delivery can move to **Review required** with an operation reference. The worker checks the original operation. The rep cannot start a replacement action on that contact. |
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

`MOCK_BLOCK_RESULT` controls card blocks. `MOCK_ACTION_RESULT` controls the other three procedures.

## Run the hybrid demo

Use short-lived AWS credentials for the two Sydney projects and the dedicated Gateway role. Follow the [Bedrock environment setup](docs/DEPLOYMENT.md#live-bedrock-with-local-mcp), then use the [Gateway and Lambda launch command](docs/DEPLOYMENT.md#live-workflows-through-the-native-lambda-target) to run the verified hybrid path on port `8005`. The same Bedrock configuration can run with loopback MCP for local workflow development.

Keep both projects on the Free plan and respect the USD 130 lab ceiling. Get approval before changing billable resources, syncing the live Knowledge Base, or running paid tests.

See the [outbox recovery and transcript handling notes](docs/DEPLOYMENT.md#outbox-recovery-and-transcript-handling) for launch, recovery, and production data controls.

## Follow a request

Set `SUPPORT_DEBUG_TRACE=1` when starting the demo. To try tracing with the local policy and MCP mocks, launch on free ports from the repository root.

```bash
SUPPORT_DEBUG_TRACE=1 SUPPORT_KNOWLEDGE_MODE=local GATEWAY_URL='' \
  SUPPORT_PORT=8001 MCP_PORT=8101 .venv/bin/python -m support.demo
```

Open [the local trace demo](http://127.0.0.1:8001/), start a simulated contact, and expand **Request trace**. Check the row for each click.

| Click or request | Stages to check |
| --- | --- |
| **Start simulated contact** (`POST /api/demo/contact`) | Contact saved in SQLite, then policy selection. Live mode shows Bedrock `Retrieve`, configured reranking, approved candidate count, and the Mantle or Converse call if one ran. |
| **Authenticate** (`POST /api/contact/actions`) | Rep and action checks, SQLite reservation, and MCP `start_verification`. A subsequent status response can show `authenticated` and the verified policy step. |
| **Confirm and submit** (`POST /api/contact/actions`) | Rep action eligibility, SQLite reservation, `block_card` or `apply_demo_action`, and the latest mock workflow status. HTTP 202 means the request was accepted. Check the workflow status for the final result. |
| `GET /api/contact` | Backend status checks. A pending operation may settle on a later poll. |

Traced API responses include a request ID. Find the same value in the terminal's `request_trace` log line or in the browser's **Network** tab under the response header `X-Request-ID`. `X-Demo-Trace` contains the stage details. The terminal records the synthetic contact UUID so you can follow multiple requests from the same call. AWS request IDs appear when the corresponding service returns one. The Gateway stage ends at the tool response and reports errors or latency visible to the API.

If there is an advisory suggestion without a workflow button, check `policy_recommendation` for the server's decision and `bedrock_policy_metadata` for rejected metadata. If a submission is denied, check `action_gate` for the reason. A `workflow_dispatch` entry means the backend attempted the MCP call. Use `workflow_result` to distinguish a pending outcome from a confirmed result.

Tracing is available in demo mode when enabled and adds no service calls. Trace rows and logs omit transcripts, policy excerpts, tokens, card references, and customer fields. Restart without `SUPPORT_DEBUG_TRACE=1` to turn it off.

## Verify

```bash
.venv/bin/python -m pip install -r requirements-test.txt
.venv/bin/python -m unittest discover -s tests -v
npm --prefix web run build
.venv/bin/python -m playwright install chromium
.venv/bin/python tests/browser_flow.py
```

The browser test starts separate API and MCP processes with temporary databases. Set `CHROMIUM_BINARY` to the executable path to use an existing Chromium or Chrome installation.
