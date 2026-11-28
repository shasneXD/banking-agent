# Sydney lab inventory and deployment

The demo includes card blocks, account blocks, phone number changes and email address changes. Card cancellation requests use the shared Block Card procedure. Live mode uses Bedrock for policy retrieval and advisory tool selection. The local training mode uses fixtures for guidance.

Read-only inventory was run on 28 November 2026 against **Sapiens Nova Lite Lab**, AWS account `640721113911`, using browser login under the named profile `sapiens-lab`. The project is active on the **Free** plan and showed approximately USD 139.99 in remaining AWS credits. The user's USD 130 spend ceiling is independent of the credit balance.

| Component | Verified state in `ap-southeast-2` |
| --- | --- |
| Bedrock Knowledge Base | `insurance-implementation-assistant-kb` (`Q3XIN8YC3L`) is ACTIVE. Type is MANAGED with managed embeddings and storage. |
| S3 source | `insurance-sample-documents` (`REWIOZQLEV`) is AVAILABLE. Its managed S3 connector points to `insurance-implementation-assistant-lab-20261121`. Ingestion `ZNG6FPRGLI` indexed four new fictional banking policies under `training/`, with zero failures. |
| Bedrock Runtime | All 40 active Sydney on-demand text models reported `NOT_AUTHORIZED` in both projects. Nova Lite and Nova Micro had zero applied on-demand requests and tokens per minute. Live SDK probes in the original project returned `ValidationException: Operation not allowed`. |
| Bedrock Mantle | An approved Sydney Responses API probe in `Sapiens.Bedrock.Probe` (`360619720021`) returned HTTP 200. GPT‑OSS 20B selected `block_card` from two tools. The new project stayed on its Free plan. |
| Reranking | The live browser tests used the Managed Knowledge Base with Bedrock's managed reranker enabled. The regional model list returned zero custom rerank models. |
| Bedrock Agents | The project listed zero Bedrock Agents. App `InvokeAgent` calls total **0**. |
| AgentCore Gateway | `insurance-implementation-assistant-gateway` (`insurance-implementation-assistant-gateway-efjiz0lp8r`) is READY with AWS IAM authentication and MCP. Its only target is `insurance-demo-tool-target` (`HPUUIIZF18`), which invokes the existing `insurance-demo-read-only-tool` Lambda. |
| AgentCore Runtime | Both projects have zero Runtimes and an applied **Total Agents per Account** quota of `0` (`L-F4575653`). AWS rejected creation in `sapiens-lab` with `maxAgents limit exceeded`. The hosted banking MCP path awaits an available Runtime slot. |
| Amazon Connect | The AWS-managed service control policy explicitly denied listing instances. AWS lists Connect Customer as unsupported in the new experience unless advanced features are activated. The demo uses a simulated contact. |

The live rep preview uses the loopback MCP server with mocked Salesforce. The hosted deployment is staged and awaits an AWS Runtime quota change.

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
aws bedrock-agentcore-control list-gateway-targets --gateway-identifier insurance-implementation-assistant-gateway-efjiz0lp8r
aws bedrock-agentcore-control list-agent-runtimes
aws connect list-instances
```

## What runs in each mode

| Hop | Data | Status |
| --- | --- | --- |
| Rep desktop → Python API | Synthetic contact ID and transcript, signed contact-scoped rep token, button action, and explicit block confirmation | **Live locally**. The contact and caller are **mocked**. |
| Python API → local policy | Fictional transcript and the repository policy | **Mocked** retrieval and recommendation. |
| Python API → Bedrock `Retrieve` | Transcript query and managed reranking. The response carries text and canonicalized S3 citations for approved policy files. | **Live** for all four workflows. |
| Python API → Bedrock Mantle Responses | Fictional transcript, eligible pre-verification policy excerpts and allowed tool schemas. GPT‑OSS 20B proposes `block_card` or `apply_demo_action` with an approved action. | **Live** in the browser acceptance test. The backend displays the retrieved policy's exact next step after verification. |
| Python API → loopback MCP | Opaque contact, representative and card references, operation ID and, for an action, a verification ID. MCP returns a correlated mock result. | **Live locally** over MCP. |
| Python API → Gateway → AgentCore Runtime | IAM-signed call carrying the same workflow fields and returned status. | **Unverified**. The existing Gateway was inventoried **live**. |
| Python MCP → Salesforce-shaped data and IVR | Mock verification or action result for the same contact | **Mocked**. |

The server validates the proposed action and its policy citation. The signed rep scope and a fresh, correlated verification result determine button eligibility. The browser sees an opaque verification operation ID and the action status. The backend validates the ID against the stored operation and the trusted workflow on each action attempt. An explicit rep confirmation is required to dispatch the tool. The backend uses its own contact and verification IDs for dispatch.

## Live Bedrock with local MCP

Use the original Sydney project's managed KB and S3 source and the new Sydney project's proven Mantle endpoint. The new project has no knowledge base. The CLI profiles keep each request scoped to its own project. [GPT‑OSS 20B model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-openai-gpt-oss-20b.html)

When an approved policy changes, sync the policies to the existing source in `sapiens-lab` after approval for AWS usage. The script validates the connector and every policy object before upload, then starts one ingestion job. The four current policies are already indexed.

```bash
export BEDROCK_POLICY_S3_PREFIX=s3://insurance-implementation-assistant-lab-20261121/training/
AWS_PROFILE=sapiens-lab AWS_DEFAULT_REGION=ap-southeast-2 .venv/bin/python connect/sync_policy.py \
  Q3XIN8YC3L REWIOZQLEV "$BEDROCK_POLICY_S3_PREFIX" --all-policies
```

Run the panel after the policy sync.

```bash
export AWS_PROFILE=sapiens-bedrock-probe AWS_REGION=ap-southeast-2
export SUPPORT_KNOWLEDGE_MODE=bedrock BEDROCK_INFERENCE_API=mantle BEDROCK_MODEL_ID=openai.gpt-oss-20b
export BEDROCK_KB_AWS_PROFILE=sapiens-lab BEDROCK_KB_ID=Q3XIN8YC3L BEDROCK_KB_RERANKING=MANAGED
export BEDROCK_POLICY_S3_PREFIX=s3://insurance-implementation-assistant-lab-20261121/training/
npm --prefix web run build
GATEWAY_URL='' SUPPORT_PORT=8004 MCP_PORT=8104 .venv/bin/python -m support.demo
```

`BEDROCK_KB_RERANKING=NONE` disables the managed reranker. Open [the live Bedrock rep panel](http://127.0.0.1:8004) and try the synthetic transcripts from the README. Each transcript is the query used for Bedrock Knowledge Base retrieval. The backend checks each returned S3 location against its exact approved URI list and gives GPT‑OSS 20B only the eligible policy excerpts. The verified next step comes from that same S3 policy. The rep action uses the real loopback MCP transport and the fictional Salesforce workflows. For a project that has working Bedrock Runtime inference, `BEDROCK_INFERENCE_API=converse` selects the existing Converse adapter.

### Live browser verification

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

## Hosted MCP prerequisites

1. Obtain one Runtime slot in `sapiens-lab`. Both Sydney projects were **Free and Active** with a quota of `0`. The self-service request for `1` was rejected because it requires a value greater than the published default of `1,000`. Ask AWS Project Support to confirm eligibility and enable one slot on the Free plan. Quote request ID `8de2a756-179e-4ad9-bacc-8ea20381aeec` for the quota API rejection. [Runtime quotas](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/bedrock-agentcore-limits.html) · [Project support](https://docs.aws.amazon.com/accounts/latest/reference/access-aws-support.html)
2. Reuse the staged 26,959,771-byte Linux ARM64 Python 3.12 ZIP at `s3://bedrock-agentcore-runtime-640721113911-ap-southeast-2-fmei6myhk/bank-workflows/5c0a59053a02a764.zip`. The dedicated role `sapiens-banking-mock-mcp-runtime` and the empty on-demand DynamoDB receipt table `sapiens-banking-mcp-receipts` are present. Configure Runtime V2 with protocol `MCP`, IAM inbound authentication, `MCP_HOST=0.0.0.0`, `MCP_PORT=8000`, `MOCK_JOBS_TABLE` and short sessions. [Runtime MCP contract](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-mcp-protocol-contract.html)
3. Check which principals can invoke the existing IAM Gateway before adding the banking tools. The new target requires representative-backend access. Add a `bank-workflows` MCP target using [the Gateway target template](../gateway/workflow-target.json). Configure outbound `GATEWAY_IAM_ROLE` credentials with SigV4 service `bedrock-agentcore` in Sydney. Scope the Runtime permissions to the new Runtime and its endpoint. Verify all five namespaced tools. The existing Gateway serves the insurance target.
4. Enable Gateway mode in the loopback rep backend using `WORKFLOW_GATEWAY_MODE=banking`, `WORKFLOW_GATEWAY_AWS_PROFILE=sapiens-lab`, `WORKFLOW_TARGET=bank-workflows`, and `GATEWAY_URL` set to the existing IAM Gateway's `/mcp` endpoint. Keep the prior Bedrock and KB profile settings. Run the four synthetic acceptance cases. The hosted mode and its verification guards passed local tests using signed MCP requests and a stubbed Gateway HTTP endpoint.

## Approved hosting estimate

The approved cap was **USD 0.50** for one Sydney Runtime, one Gateway target, the shared receipt table and four synthetic browser contacts. Estimated gross setup and test usage was **USD 0.08–0.15** before credits. It assumes consumption-only Runtime V2, a 60-second idle timeout, a 120-second session maximum and up to 80 short Runtime sessions and 400 Gateway operations. The existing private S3 artifact bucket, IAM Gateway, managed Knowledge Base and GPT‑OSS 20B endpoint are reused. Incremental idle cost after deployment is estimated below **USD 0.02/month**.

AWS lists Managed Knowledge Base standard retrieval at USD 1 per 1,000 calls, its managed reranker at USD 0, and index storage at USD 5 per GB of raw data per month. Gateway calls are listed at USD 0.005 per 1,000, with separate tool indexing and Runtime consumption charges. [Bedrock pricing](https://aws.amazon.com/bedrock/pricing/) · [AgentCore pricing](https://aws.amazon.com/bedrock/agentcore/pricing/) · [S3 pricing](https://aws.amazon.com/s3/pricing/) · [CloudWatch pricing](https://aws.amazon.com/cloudwatch/pricing/)

AWS blocked Runtime creation before the target and hosted tests. The staged ZIP is the main incremental idle charge, about **USD 0.001/month** at this size. The receipt table is empty and uses on-demand capacity. [DynamoDB pricing](https://aws.amazon.com/dynamodb/pricing/)

## Existing Connect host integration

`SUPPORT_MODE=connect` reads the assigned contact and its assistant messages through `DescribeContact` and `ListMessages`. The [Salesforce Lightning component](../salesforce/lwc/bankingContactPanel) can open the panel with a short-lived server-issued JWT bound to a representative, contact, card and permissions. The authenticated parent passes context only to the configured panel frame and clears it at disconnect. The [voice flow guide](../connect/flow-build-guide.md) describes the integration boundary. Connect and Salesforce hosting are unverified in this project.

[AWS service availability for the new experience](https://docs.aws.amazon.com/accounts/latest/reference/supported-services-sign-up-new.html) · [Managed KB retrieval](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-retrieve.html) · [MCP Runtime deployment](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-mcp.html)
