# Sydney lab inventory and deployment

The demo includes card blocks, account blocks, phone number changes and email address changes. Card cancellation requests use the shared Block Card procedure. Live mode uses Bedrock for policy retrieval and advisory tool selection. The local training mode uses fixtures for guidance.

Initial read-only inventory on 28 November 2026 covered **Sapiens Nova Lite Lab**, AWS account `640721113911`, using browser login under the named profile `sapiens-lab`. The project was active on the **Free** plan and showed approximately USD 139.99 in remaining AWS credits at that check. The user's USD 130 spend ceiling is independent of the credit balance. The table includes subsequent verification.

| Component | Verified state in `ap-southeast-2` |
| --- | --- |
| Bedrock Knowledge Base in the Lab | `insurance-implementation-assistant-kb` (`Q3XIN8YC3L`) is ACTIVE. Type is MANAGED with managed embeddings and storage. |
| S3 source in the Lab | `insurance-sample-documents` (`REWIOZQLEV`) is AVAILABLE. Its managed S3 connector points to `insurance-implementation-assistant-lab-20261121`. Ingestion `ZNG6FPRGLI` indexed four new fictional banking policies under `training/`, with zero failures. |
| Bedrock Runtime inference API | In the initial inference audit, all 40 active Sydney on-demand text models reported `NOT_AUTHORIZED` in both projects. Nova Lite and Nova Micro had zero applied on-demand requests and tokens per minute. Live SDK probes in the original project returned `ValidationException: Operation not allowed`. |
| Bedrock Mantle | An approved Sydney Responses API probe in `Sapiens.Bedrock.Probe` (`360619720021`) returned HTTP 200. GPT‑OSS 20B selected `block_card` from two tools. The new project stayed on its Free plan. |
| Reranking | The live browser tests used the Managed Knowledge Base with Bedrock's managed reranker enabled. The regional model list returned zero custom rerank models. |
| Bedrock Agents | The project listed zero Bedrock Agents. App `InvokeAgent` calls total **0**. |
| AgentCore Gateway | `insurance-implementation-assistant-gateway` (`insurance-implementation-assistant-gateway-efjiz0lp8r`) is READY with AWS IAM, the existing insurance target, and the verified banking Lambda target `bank-workflows-lambda` (`AELPXFI83P`). |
| AgentCore Runtime | The Lab had zero Runtimes and an applied **Total Agents per Account** quota of `0` (`L-F4575653`) on 30 November 2026. The last verified Probe check on 29 November 2026 also showed zero Runtimes and a quota of `0`. AWS previously rejected creation in the Lab with `maxAgents limit exceeded`. The Runtime-backed MCP path is staged. |
| Amazon Connect | The AWS-managed service control policy explicitly denied listing instances. AWS lists Connect Customer as unsupported in the new experience unless advanced features are activated. The demo uses a simulated contact. |

The verified hybrid preview serves React and FastAPI on loopback. The API uses the Probe project's managed Knowledge Base and GPT‑OSS 20B endpoint for advice and the Lab project's AgentCore Gateway and native Lambda target for workflow calls. SQLite keeps the local request ledger. DynamoDB stores the mock verification and action receipts returned by Lambda. Salesforce, IVR and all banking effects are simulated.

## Inference diagnosis

The [Free-plan Bedrock checklist](bedrock-free-plan-checklist.md) records the full Sydney model and quota audit, how to check adjustability, and what to send to AWS Project Support.

The Sydney model catalog reported Nova Lite and Nova Micro as regionally available and both showed available agreement and entitlement. IAM simulation allowed `bedrock:InvokeModel` for Nova Lite. Applied quotas for Nova Lite were **0 requests/minute** and **0 tokens/minute**, with Sydney AWS defaults of **200 requests/minute** and **200,000 tokens/minute**. Applied quotas were also zero for Nova Micro, Nova Pro and GPT OSS 20B. The Nova request and token quotas are marked non-adjustable in Service Quotas.

| Model | API | AWS request ID |
| --- | --- | --- |
| `amazon.nova-lite-v1:0` | `Converse` | `66c780aa-a04b-4fda-8bad-a4a85939dc60` |
| `amazon.nova-lite-v1:0` | `InvokeModel` | `d7852520-b12c-41ab-af10-86478f900125` |
| `amazon.nova-micro-v1:0` | `Converse` with `toolConfig` | `af4c2c87-3320-44d5-a049-9b875167ef32` |

AWS documents the exact `InvokeModel` error as a symptom of an account security restriction. The combination of failures and zero applied quotas points to project-level Bedrock access. Ask AWS Support to identify the restriction and confirm whether it can be lifted on the Free plan. [AWS error guidance](https://repost.aws/knowledge-center/bedrock-invokemodel-api-error) · [Project support in AWS Settings](https://docs.aws.amazon.com/accounts/latest/reference/access-aws-support.html)

The new Sydney project **Sapiens.Bedrock.Probe** (`360619720021`, CLI profile `sapiens-bedrock-probe`) also reported Nova Micro as `NOT_AUTHORIZED` with zero on-demand requests and tokens per minute. Its separate Mantle endpoint returned `block_card` in the live probe. The [probe record](bedrock-free-plan-checklist.md#mantle-probe-record) contains the request ID and token usage.

Repeat the main inventory reads from a terminal where `aws` is on the PATH.

```bash
export AWS_PROFILE=sapiens-lab AWS_REGION=ap-southeast-2
aws sts get-caller-identity
aws bedrock-agent get-knowledge-base --knowledge-base-id Q3XIN8YC3L
aws bedrock-agent get-data-source --knowledge-base-id Q3XIN8YC3L --data-source-id REWIOZQLEV
aws s3api list-objects-v2 --bucket insurance-implementation-assistant-lab-20261121
aws bedrock get-foundation-model-availability --model-id amazon.nova-lite-v1:0
aws bedrock get-foundation-model-availability --model-id amazon.nova-micro-v1:0
aws service-quotas get-service-quota --service-code bedrock --quota-code L-E118F160
aws service-quotas get-service-quota --service-code bedrock-agentcore --quota-code L-F4575653
aws bedrock-agentcore-control list-gateway-targets --gateway-identifier insurance-implementation-assistant-gateway-efjiz0lp8r
aws bedrock-agentcore-control list-agent-runtimes
aws connect list-instances
```

## What runs in each mode

| Hop | Data | Status |
| --- | --- | --- |
| Rep desktop → Python API | Synthetic contact ID and transcript, signed contact-scoped rep token, action ID, explicit confirmation, and signed confirmation ID | **Live locally**. The contact and caller are **mocked**. |
| Python API → SQLite request ledger | Contact scope, approved policy reference, bounded suggestion, workflow operation IDs, confirmation fingerprint, and dispatch state | **Live locally** in both preview modes. |
| Python API → local policy | Fictional transcript and the repository policy | **Mocked** retrieval and recommendation. |
| Python API → Bedrock `Retrieve` | Transcript query with managed reranking. The response carries excerpts, canonical S3 citations, and the metadata attached to the retrieved policy chunks. | **Live** for all four workflows. |
| Python API → Bedrock Mantle Responses | Minimized fictional transcript, eligible policy excerpts, and advisory tool schemas. The strict parser can accept a known action ID as a suggestion. | **Live** in the earlier browser acceptance test. The current screen uses fixed labels for suggestions and reviewed policy copy for instructions. |
| Python API → loopback MCP | Opaque contact, representative and card references, operation ID and, for an action, a verification ID. MCP returns a correlated mock result. | **Live locally** over MCP. |
| Python API → Gateway → Lambda | IAM-signed MCP calls carry opaque contact, representative and card references, and verification and operation IDs. Lambda returns the correlated mock status. | **Live** AWS transport. |
| Lambda → DynamoDB | Synthetic workflow records and correlated verification and action statuses. A transaction checks the same-scope verification before recording a mock action. | **Live** AWS persistence. |
| Loopback MCP or Python Lambda → workflow mock | Simulated IVR verification and Salesforce-shaped result for the same contact. The loopback worker persists its own receipts in SQLite. | **Mocked** verification and banking effects. |
| Python API → Gateway → AgentCore Runtime | Intended IAM-signed MCP path carrying the same workflow fields. | **Staged and blocked** by the applied Runtime quota. |

FastAPI determines eligibility independently using the synthetic transcript, approved policy evidence, signed rep scope, and fresh verification from the same workflow. The confirmation ID binds the active contact, verification, action, target, and reviewed copy. FastAPI validates it after explicit rep confirmation and dispatches with its own contact and verification IDs.

## Live Bedrock with local MCP

**Sapiens.Bedrock.Probe** (`360619720021`) contains the Sydney managed Knowledge Base `sapiens-banking-policies` (`LPCYGQ2TER`), the managed S3 data source `fictional-banking-s3-policies` (`CYMBX3A86H`), and the private bucket `sapiens-bedrock-probe-policies-360619720021-ap-southeast-2`. The Knowledge Base role can list this bucket and read only `training/*`. The same CLI profile, `sapiens-bedrock-probe`, signs both Knowledge Base retrieval and GPT‑OSS 20B inference on Bedrock Mantle. [GPT‑OSS 20B model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-openai-gpt-oss-20b.html)

When an approved policy changes, sync it to the Probe source after approval for AWS usage. The script validates the connector and every policy object before upload, then starts one ingestion job.

```bash
export BEDROCK_POLICY_S3_PREFIX=s3://sapiens-bedrock-probe-policies-360619720021-ap-southeast-2/training/
AWS_PROFILE=sapiens-bedrock-probe AWS_DEFAULT_REGION=ap-southeast-2 .venv/bin/python connect/sync_policy.py \
  LPCYGQ2TER CYMBX3A86H "$BEDROCK_POLICY_S3_PREFIX" --all-policies
```

Run the panel after the policy sync.

```bash
export AWS_PROFILE=sapiens-bedrock-probe AWS_REGION=ap-southeast-2
export SUPPORT_KNOWLEDGE_MODE=bedrock BEDROCK_INFERENCE_API=mantle BEDROCK_MODEL_ID=openai.gpt-oss-20b
unset BEDROCK_KB_AWS_PROFILE
export BEDROCK_KB_ID=LPCYGQ2TER BEDROCK_KB_RERANKING=MANAGED
export BEDROCK_POLICY_S3_PREFIX=s3://sapiens-bedrock-probe-policies-360619720021-ap-southeast-2/training/
npm --prefix web run build
GATEWAY_URL='' SUPPORT_PORT=8005 MCP_PORT=8105 \
  SUPPORT_DB=.state/bedrock-loopback-support.sqlite3 MOCK_BANK_DB=.state/bedrock-loopback-bank.sqlite3 \
  .venv/bin/python -m support.demo
```

`BEDROCK_KB_RERANKING=NONE` disables the managed reranker. Open [the live Bedrock rep panel](http://127.0.0.1:8005) and try the synthetic transcripts from the README. The minimized transcript queries the Knowledge Base. The backend checks each returned S3 location against its exact approved URI list and gives GPT‑OSS 20B only the eligible policy excerpts. The verified next step comes from the reviewed server copy of the matched policy. The rep action uses the real loopback MCP transport and the fictional Salesforce workflows. For a project that has working Bedrock Runtime inference, `BEDROCK_INFERENCE_API=converse` selects the existing Converse adapter.

The expanded fictional policies include scope, eligibility, a representative checklist, escalation routes and outcome records. Public Australian banking guidance informed the structure and terminology. The S3 files contain policy text with placeholders for values held by the backend until verification. The application asks Bedrock for up to 12 reranked excerpts across the four approved S3 files in one `Retrieve` call. It uses the decision excerpt when present and extracts the exact post-verification step separately. Probe ingestion `K1THRCKN7S` updated the four Markdown policies with zero failures. [CommBank card guidance](https://www.commbank.com.au/support/lost-stolen-or-damaged-card-support-page.html) · [NAB fraud guidance](https://www.nab.com.au/about-us/security/report-fraud-scams) · [ANZ Plus contact details](https://www.anz.com.au/plus/support/profile-security/updating-your-details/updating-your-personal-details/) · [ASIC Moneysmart transaction guidance](https://moneysmart.gov.au/banking/bank-transaction-problems) · [Managed search API](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_agent-runtime_ManagedSearchConfiguration.html)

### Policy metadata for procedure controls

Each active policy has a colocated `<filename>.metadata.json` with four typed string attributes. The sync validates all documents and sidecars before writing, uploads the JSON files first, then writes the Markdown files and starts one ingestion job. The four new JSON objects and their four Markdown documents total 13,628 bytes. [Managed Knowledge Base S3 metadata](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-ds-s3.html#kb-managed-ds-s3-connector-parameters)

| Sidecar under `training/` | Procedure name | Button | Confirmation | Action ID |
| --- | --- | --- | --- | --- |
| `lost-debit-card.md.metadata.json` | Card Block Procedure | Block Card | Customer confirmed this card should be blocked | `BLOCK_CARD` |
| `block-account.md.metadata.json` | Account Block Procedure | Block Account | Customer confirmed this account should be blocked | `BLOCK_ACCOUNT` |
| `change-phone-number.md.metadata.json` | Registered Phone Number Change Procedure | Change Phone Number | Customer confirmed replacing the registered phone number | `CHANGE_PHONE` |
| `change-email-address.md.metadata.json` | Registered Email Address Change Procedure | Change Email Address | Customer confirmed this new fictional email address | `CHANGE_EMAIL` |

For a stolen card, FastAPI independently matches the request to the card block procedure. In hybrid mode, it requires `Retrieve` evidence from the approved `lost-debit-card.md` URI with metadata matching the reviewed sidecar. It then returns the reviewed procedure name, button label, confirmation, and stable action ID. GPT‑OSS 20B can supply a separate read-only suggestion, even if it names another policy. Missing, invalid, or conflicting evidence leaves mutation controls unavailable.

After trusted same-contact verification, FastAPI issues a signed confirmation ID for **Block Card**. The rep checks the confirmation and clicks the button. React sends `BLOCK_CARD` and the signed ID. FastAPI rechecks authorization and confirmation and reserves the operation and dispatch together. The worker checks the approval again before calling `block_card` through MCP. Earlier recorded receipts remain readable. Open a fresh training contact for decisions made before the server-owned policy selection was introduced. This control path was verified locally using stubbed Bedrock responses and mock workflows.

Probe ingestion `HGUY7LTTA2` completed after scanning all four policies and all four sidecars. It updated four documents and their metadata with zero failures. The metadata rollout and four live workflow checks were approved up to USD 0.05. Incremental idle storage is estimated below USD 0.01/month. [Bedrock pricing](https://aws.amazon.com/bedrock/pricing/) · [S3 pricing](https://aws.amazon.com/s3/pricing/)

In the earlier metadata rollout, live Bedrock `Retrieve` returned the exact approved S3 URI and expected metadata values for all four procedures. Four end-to-end Chromium tests checked the rendered procedure name, button label and confirmation, the stable action ID, the verified next step and citation, HTTP 409 before verification, and HTTP 422 without confirmation. Each confirmed action returned a mock receipt over AgentCore Gateway and Lambda. Both AWS projects reported Free and Active at that cutover.

| Synthetic transcript | Approved Probe S3 policy | Confirmed mock receipt |
| --- | --- | --- |
| “My debit card was stolen on the train this morning.” | `training/lost-debit-card.md` | `c40b5d78-76e6-49ef-9efe-007aaa755cc4` |
| “Please freeze my bank account. I don't recognize a transfer.” | `training/block-account.md` | `5de9cb51-5224-4019-989b-a05ac0680d54` |
| “I want to add a new phone number” | `training/change-phone-number.md` | `3785cd8e-7c66-42bb-a446-d2b8e300b2f1` |
| “I need to update my email address on my account.” | `training/change-email-address.md` | `131f8245-3455-4565-b3c7-53508960c035` |

### Probe browser verification

Ingestion `XCMTLMYBUH` completed with four documents scanned, four newly indexed, and zero failures. A separate browser preview used the Probe Knowledge Base and Probe GPT‑OSS 20B with loopback MCP. Each scenario returned HTTP 409 before verification and HTTP 422 without confirmation. After authentication, the panel displayed the exact next step from the same S3 citation. Each confirmed rep action returned a mock receipt.

| Transcript | GPT‑OSS 20B selection | Probe S3 policy | Confirmed mock receipt |
| --- | --- | --- | --- |
| “My debit card was stolen on the train this morning.” | **Block Card** | `training/lost-debit-card.md` | `29901d7e-847e-4a07-ad9c-5e5c3beee0db` |
| “Please freeze my bank account. I don't recognize a transfer.” | **Block Account** | `training/block-account.md` | `82b23fa3-216a-4af8-a376-1f59ac98364d` |
| “I want to add a new phone number” | **Change Phone Number** | `training/change-phone-number.md` | `bdce8f1c-9935-4c70-b344-c768ca585ff4` |
| “I need to update my email address on my account.” | **Change Email Address** | `training/change-email-address.md` | `86da17bd-8a84-43a4-a995-558532093a24` |

Both projects returned **Free and Active**. The approved cap for this setup and verification was USD 0.10. Estimated gross AWS usage was under USD 0.01 for one ingestion and four contacts, with under USD 0.01 per idle month for the added S3 and index storage. [Bedrock pricing](https://aws.amazon.com/bedrock/pricing/) · [S3 pricing](https://aws.amazon.com/s3/pricing/)

### Earlier browser verification with the Lab Knowledge Base

- “I want to cancel my credit card” retrieved `training/lost-debit-card.md` and selected **Block Card**. A premature submission returned HTTP 409. After verification, the panel displayed the exact cited S3 instruction. A submission without confirmation returned HTTP 422. The confirmed mock workflow returned receipt `834f3bdb-1a2f-49ac-b7ea-20389fe53696`.
- “I want to add a new phone number” retrieved `training/change-phone-number.md` and selected **Change Phone Number**. A failed mock verification kept the action disabled and the next step hidden.
- The verified preview ran at `http://127.0.0.1:8005/`. Both Sydney projects remained on their Free plans. The two cases used the real Bedrock Knowledge Base and Mantle endpoint with loopback MCP and mocked Salesforce.

The follow-up browser tests used successful mock verification. Each action completed after explicit confirmation, and each next step cited the selected S3 policy from `s3://insurance-implementation-assistant-lab-20261121/training/`.

| Transcript | GPT‑OSS 20B selection | S3 policy file | Confirmed mock receipt |
| --- | --- | --- | --- |
| “Please freeze my bank account. I don't recognize a transfer.” | **Block Account** | `block-account.md` | `8292042e-1284-4987-95ce-7bc9f545fa0d` |
| “I need to update my email address on my account.” | **Change Email Address** | `change-email-address.md` | `87030e7f-1101-4119-830c-2354bcfec3ee` |
| “I want to add a new phone number” | **Change Phone Number** | `change-phone-number.md` | `462af30a-debd-4b0e-b745-bca2cd2cd63c` |
| “My debit card was stolen on the train this morning.” | **Block Card** | `lost-debit-card.md` | `9e1ef7ab-ee86-4698-bb32-ebece7029e63` |

## Live workflows through the native Lambda target

The Lab's IAM-authenticated AgentCore Gateway serves `bank-workflows-lambda` (`AELPXFI83P`) at its MCP endpoint. The Gateway invokes the Python 3.12 function `sapiens-banking-mock-workflows` directly and passes the tool name in trusted invocation context. The function delegates the five tools to the shared mock banking workflow and the on-demand `sapiens-banking-mcp-receipts` DynamoDB table. The rollout inventory showed 10 unreserved Lambda concurrent executions. [Native Lambda targets](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-add-target-lambda.html)

For deployment changes after AWS spend approval, use the [Lambda target template](../gateway/banking-lambda-target.json) and the handler at `lambda/banking_workflows/lambda_function.py`. Package the handler as `lambda_function.py` at the ZIP root alongside `workflows/__init__.py`, `workflows/demo_actions.py`, `workflows/mock_salesforce.py` and `workflows/dynamo.py`. The function uses on-demand Python 3.12 with a five-second timeout and `MOCK_JOBS_TABLE=sapiens-banking-mcp-receipts`. The banking invocation permission grants the Gateway role `lambda:InvokeFunction` on the banking function's ARN. The function role gets `dynamodb:GetItem`, `dynamodb:PutItem`, and `dynamodb:ConditionCheckItem` on the receipt table and write access to its own short-retention logs. [Gateway IAM permissions](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-prerequisites-permissions.html) · [DynamoDB transaction permissions](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis-iam.html)

The Gateway Policy engine enforces Cedar rules for the five exact banking tool names and the dedicated rep backend principal. The rules preserve access to `insurance-demo-tool-target___lookup_insurance_demo_config` for its existing IAM callers. [Cedar IAM principals](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy-conditions.html) · [Gateway policy enforcement](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy-getting-started.html)

The dedicated backend profile is `sapiens-banking-gateway`. Use it with `WORKFLOW_GATEWAY_MODE=banking`, `WORKFLOW_TARGET=bank-workflows-lambda`, `WORKFLOW_GATEWAY_AWS_PROFILE=sapiens-banking-gateway`, and `GATEWAY_URL` set to the Lab Gateway MCP endpoint. The Gateway denied banking calls from the lab operator profile, exposed all five banking tools to the rep backend profile, and continued to serve the existing read-only insurance tool.

To launch the Gateway preview from the repository root, use the Bedrock exports and build command above, then run the following on a free port. The `sapiens-banking-gateway` profile uses the authenticated `sapiens-lab` profile as its credential source.

```bash
GATEWAY_URL=https://insurance-implementation-assistant-gateway-efjiz0lp8r.gateway.bedrock-agentcore.ap-southeast-2.amazonaws.com/mcp \
  WORKFLOW_GATEWAY_MODE=banking WORKFLOW_TARGET=bank-workflows-lambda \
  WORKFLOW_GATEWAY_AWS_PROFILE=sapiens-banking-gateway SUPPORT_PORT=8005 \
  SUPPORT_DB=.state/bedrock-preview-support.sqlite3 .venv/bin/python -m support.demo
```

For the browser request trace and matching terminal logs, set `SUPPORT_DEBUG_TRACE=1` before launching. The trace shows the configured Gateway target and IDs returned by the service when available. [Follow a request](../README.md#follow-a-request)

The initial Lambda rollout verified all four workflows against the expanded Markdown policies before the metadata migration. Account and phone required a second attempt after the first run returned no recommendation. Each successful run checked the cited S3 policy, rejected early and unconfirmed action requests, and returned a mock receipt.

| Policy | Confirmed mock receipt via Gateway and Lambda |
| --- | --- |
| `training/lost-debit-card.md` | `2466c72f-e93e-45f6-8ac2-9d0a8c6d7084` |
| `training/block-account.md` | `197c573d-ab5b-440d-95b8-4b649090e334` |
| `training/change-phone-number.md` | `0f11d95b-21ca-41ac-b5a3-e838738edc1e` |
| `training/change-email-address.md` | `b8c29da5-cae1-432c-9cc8-ae612b8ef6f9` |

### Estimated Sydney usage for setup and four contacts

| Component | Conservative gross estimate |
| --- | --- |
| Existing Gateway and Cedar authorization | About USD 0.012 for up to 400 MCP operations and 400 tool authorization checks. |
| On-demand Lambda | Up to USD 0.013 for 200 calls at 512 MiB and up to five seconds each. |
| DynamoDB and CloudWatch Logs | Up to USD 0.015 for receipt operations and up to 10 MB of logs. |
| Probe S3 sync, Bedrock retrieval, and GPT‑OSS 20B | Under USD 0.01 for four policies and four contacts. Managed embeddings and reranking carry no separate usage charge. |

Estimated total is **under USD 0.05 before credits**, with a proposed **USD 0.10 approval cap**. Estimated incremental idle storage is **under USD 0.01/month** at demo scale with short log retention. Subsequent tool calls on the shared Gateway include Cedar authorization charges when the policy engine is attached. Both projects are on the Free plan. [AgentCore pricing](https://aws.amazon.com/bedrock/agentcore/pricing/) · [Lambda pricing](https://aws.amazon.com/lambda/pricing/) · [DynamoDB pricing](https://aws.amazon.com/dynamodb/pricing/on-demand/) · [CloudWatch pricing](https://aws.amazon.com/cloudwatch/pricing/) · [Bedrock pricing](https://aws.amazon.com/bedrock/pricing/)

## Outbox recovery and transcript handling

FastAPI stores the verified and confirmed operation, its approval fingerprint, and its outbox entry in the same SQLite transaction. The worker starts with the app, claims due entries with a fenced lease, and marks a delivery attempt before it calls MCP. It recovers committed entries after restart and uses the original operation UUID for every status check and any eligible redelivery. The worker rechecks the correlated workflow status, current verification, and approved policy before delivery. A transport exception leaves the outcome open for reconciliation. [AWS transactional outbox guidance](https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/transactional-outbox.html)

- **Pending** means processing or reconciliation is in progress. If a correlated status check finds no receipt and verification is still valid, the rep can request redelivery with the same operation ID. The worker checks the authority again before sending it. Each demo contact supports one mutation.
- **Review required** means the worker has exhausted the initial 60-second window or could not reconfirm current verification, assignment, or recorded policy approval for a delivery. Automatic checks continue at a slower rate for up to 10 minutes from reservation. The rep workspace shows the operation reference and does slower status checks while open. Review the existing operation with the workflow owner before authorizing any replacement. A missing receipt or network failure alone is insufficient evidence to start a replacement. A late correlated terminal receipt settles the existing operation.
- **Restart and migration.** Start the API and worker on the same SQLite file on a single host. A ledger binds to the configured workflow authority. Use distinct files when changing the Gateway target, switching to loopback, or pointing at a different mock receipt store. Older reservations migrate as status checks unless a terminal receipt is already saved. A hybrid restart can make billable status calls for unfinished operations. Get approval before launching those checks.

The demo masks recognizable payment, contact, and authentication values before storage, retrieval, or inference. The browser retains the synthetic contact ID and session token for reload. The sanitizer is designed for fictional inputs and can miss unlabeled or unusual sensitive details. Older database rows and backups require their own review and approved cleanup.

Before a real call feed is enabled, have the bank's data owner and security team agree on the following controls.

| Control | Decision to record |
| --- | --- |
| Access | Limit transcript access to the currently assigned rep and scoped workload identities. Restrict audit and investigation access and record who can approve exceptions. |
| Encryption | Use TLS between services and bank-approved encryption and key policies for the ledger, transcript store, logs, and backups. Run the production worker against a shared managed database with equivalent transactional guarantees. |
| Retention and deletion | Set separate retention periods for minimized transcripts, workflow receipts, and audit records. Define approved hold, deletion, and backup expiry procedures, and test that deletion is reflected across the approved stores. |
| Live redaction | Validate minimization before the real-time inference path. Amazon Connect's documented voice-file redaction happens after disconnect and can miss sensitive details. [Amazon Connect redaction guidance](https://docs.aws.amazon.com/connect/latest/adminguide/sensitive-data-redaction.html) |

## Staged AgentCore Runtime prerequisites

1. Obtain an applied Runtime slot in `sapiens-lab`. The Lab still had a Sydney quota of `0` on 30 November 2026. The historical self-service request for `1` was rejected because it requires a value greater than the published default of `1,000`. Ask AWS Project Support to confirm eligibility and enable one slot on the Free plan. Quote request ID `8de2a756-179e-4ad9-bacc-8ea20381aeec` for the quota API rejection. Check the applied quota again before resuming deployment. [Runtime quotas](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/bedrock-agentcore-limits.html) · [Applied quotas](https://docs.aws.amazon.com/servicequotas/latest/userguide/gs-request-quota.html) · [Project support](https://docs.aws.amazon.com/accounts/latest/reference/access-aws-support.html)
2. Reuse the staged 26,959,771-byte Linux ARM64 Python 3.12 ZIP at `s3://bedrock-agentcore-runtime-640721113911-ap-southeast-2-fmei6myhk/bank-workflows/5c0a59053a02a764.zip`, the dedicated role `sapiens-banking-mock-mcp-runtime`, and the on-demand DynamoDB receipt table `sapiens-banking-mcp-receipts` already used by Lambda. Configure Runtime V2 with protocol `MCP`, IAM inbound authentication, `MCP_HOST=0.0.0.0`, `MCP_PORT=8000`, `MOCK_JOBS_TABLE` and short sessions. [Runtime MCP contract](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-mcp-protocol-contract.html)
3. Add the `bank-workflows` MCP target using [the Gateway target template](../gateway/workflow-target.json). Configure outbound `GATEWAY_IAM_ROLE` credentials with SigV4 service `bedrock-agentcore` in Sydney and scope Runtime permissions to the new Runtime and endpoint. Authorize the dedicated rep backend principal in Cedar for all five Runtime target tool names. Verify those tool names and preserve the existing Lambda and insurance target access during the test.
4. In a separate loopback rep preview, set `WORKFLOW_GATEWAY_MODE=banking`, `WORKFLOW_GATEWAY_AWS_PROFILE=sapiens-banking-gateway`, `WORKFLOW_TARGET=bank-workflows`, and `GATEWAY_URL` to the existing IAM Gateway's `/mcp` endpoint. Keep the Probe Bedrock settings and run the four synthetic acceptance cases. Local tests covered signed MCP requests and verification guards with a stubbed Gateway HTTP endpoint. Live Runtime tests await deployment.

## Approved Runtime deployment estimate

The approved cap was **USD 0.50** for one Sydney Runtime, one Gateway target, the shared receipt table and four synthetic browser contacts. Estimated gross setup and test usage was **USD 0.08–0.15** before credits. It assumes consumption-only Runtime V2, a 60-second idle timeout, a 120-second session maximum and up to 80 short Runtime sessions and 400 Gateway operations. The existing private S3 artifact bucket, IAM Gateway, managed Knowledge Base and GPT‑OSS 20B endpoint are reused. Incremental idle cost after deployment is estimated below **USD 0.02/month**.

AWS lists Managed Knowledge Base standard retrieval at USD 1 per 1,000 calls, its managed reranker at USD 0, and index storage at USD 5 per GB of raw data per month. Gateway calls are listed at USD 0.005 per 1,000, with separate tool indexing and Runtime consumption charges. [Bedrock pricing](https://aws.amazon.com/bedrock/pricing/) · [AgentCore pricing](https://aws.amazon.com/bedrock/agentcore/pricing/) · [S3 pricing](https://aws.amazon.com/s3/pricing/) · [CloudWatch pricing](https://aws.amazon.com/cloudwatch/pricing/)

AWS blocked Runtime creation before the Runtime-backed target and live tests. The staged ZIP is the main Runtime-specific idle charge, estimated at **USD 0.001/month** at this size. The shared on-demand table already stores synthetic workflow receipts for the separate Lambda deployment. [DynamoDB pricing](https://aws.amazon.com/dynamodb/pricing/)

## Existing Connect host integration

`SUPPORT_MODE=connect` checks assignment through `DescribeContact`. A trusted host must set `policy_action: "BLOCK_CARD"` in the short-lived signed JWT for a contact approved for that specific procedure. FastAPI also requires the relevant permissions. The [Salesforce Lightning component](../salesforce/lwc/bankingContactPanel) can open the panel with that JWT, bound to a representative, contact, and card. The authenticated parent passes context only to the configured panel frame and clears it at disconnect. The [voice flow guide](../connect/flow-build-guide.md) describes the integration boundary. Connect and Salesforce hosting are unverified in this project.

[AWS service availability for the new experience](https://docs.aws.amazon.com/accounts/latest/reference/supported-services-sign-up-new.html) · [Managed KB retrieval](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-retrieve.html) · [MCP Runtime deployment](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-mcp.html)
