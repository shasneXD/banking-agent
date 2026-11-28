# Connect lab configuration

The default run in the README needs no cloud account. The steps below connect the panel to an existing AWS lab. Salesforce verification and card blocking continue to use the mock in both modes. IDs, permissions, timings, and CSS labels are proposed application contracts.

## 1. Index the policy and configure the Connect assistant

1. Use an existing Connect instance/assistant and an S3-backed Bedrock knowledge base in the same region. Choose a dedicated training prefix. Set the AWS CLI/SDK region and credentials in the setup shell. Run `python connect/sync_policy.py KB_ID DATA_SOURCE_ID s3://YOUR_BUCKET/training/lost-debit-card.md`. It uploads the bundled fictional policy to that exact key and waits for ingestion.
2. Deploy [lab-resources.yaml](../connect/lab-resources.yaml) with the existing assistant ID, Bedrock KB ARN, and a Connect-trusted access role that can retrieve from that KB. The stack creates the assistant association and a DynamoDB table for the fictional receipts. If the same KB is already associated, reuse the association and provision just the table with a string partition key named `pk`.
3. In Connect AI Agent Designer select an **Orchestration** agent for **Agent Assistance**. Edit the built-in **Retrieve** tool, select the external KB association, add the [agent instructions](agent-instructions.md) to the existing orchestration prompt, and save/publish the version. Use that version for the lab's agent-assistance configuration. Keep all action tools exclusively on the rep gateway. The default retrieval configuration uses the service ordering. For optional reranking, deploy [the rerank Lambda](../lambda/rerank_policy/lambda_function.py) with `RERANK_MODEL_ARN` set to a supported model in the chosen region. Grant its execution role bedrock:Rerank and permission to invoke that model. Register [rerank-target.json](../gateway/rerank-target.json) on the **read-only assistant gateway**, grant that gateway permission to invoke the Lambda, and enable the tool in the orchestration agent's tool configuration and security profile. The tool ranks retrieved passage texts before generation and returns their indices so original citations are preserved.
4. In the lab voice flow, enable real-time conversational analytics for the test call and associate the correct Connect assistant. For an exported flow without these blocks, run `python connect/prepare_flow.py exported.json ASSISTANT_ARN > draft.json`, review/import the new draft, and select the orchestration agent in the block or via the domain default. The generator preserves the original routing and falls back to it if assistance is unavailable. Use fictional calls with recording consent.
5. During an assigned test call, check that the session has a BOT text message with a citation to the training policy. The backend looks up the session from the Connect contact. It never accepts a session ARN or assistant response from the browser. Source scoping uses the configured S3 prefix. An exact match to the configured lost-card document proposes Authenticate. If the tenant outputs another citation representation, inspect its official reference fields before updating that mapping.

[AWS setup](https://docs.aws.amazon.com/connect/latest/adminguide/ai-agent-initial-setup.html) · [Retrieve tool association](https://docs.aws.amazon.com/connect/latest/adminguide/multiple-knowledge-base-setup-and-content-segmentation.html) · [Session messages](https://docs.aws.amazon.com/connect/latest/APIReference/API_amazon-q-connect_ListMessages.html)

## 2. Publish the representative-only MCP target

Build the image from the repository root with `docker buildx build --platform linux/arm64 -f workflows/Dockerfile .` and publish to your lab ECR repository. Deploy it as an MCP-protocol AgentCore Runtime. Set `MOCK_JOBS_TABLE` to the stack's table name so all runtime instances see the same receipts. Grant its runtime role GetItem, PutItem, and ConditionCheckItem on that table for the conditional transactions. The runtime serves streamable HTTP on port 8000 at /mcp and reports health at /ping.

Create an IAM-authenticated gateway dedicated to the rep backend. Fill the gateway ID, encoded Runtime invocation endpoint, and region in [workflow-target.json](../gateway/workflow-target.json). Register with `aws bedrock-agentcore-control create-gateway-target --cli-input-json file://gateway/workflow-target.json`. The gateway execution role needs InvokeAgentRuntime on this runtime. The backend role needs InvokeGateway on this gateway, connect:DescribeContact on its instance's contacts and wisdom:ListMessages on the permitted sessions/assistant. Grant the orchestration agent only policy retrieval and any independently authorized read-only tools. Keep the backend's gateway identity out of the browser.

[AWS MCP targets](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-target-MCPservers.html) · [Gateway tools](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-tool-naming.html)

## 3. Run the backend and embed the panel

Build the frontend as in the README. Serve the API behind HTTPS with `uvicorn support.app:create_app --factory`. For this lab run a single backend host with a persistent local volume for its SQLite ledger. Use a shared transactional ledger before scaling the backend across hosts.

| Backend variable | Value |
| --- | --- |
| SUPPORT_MODE | connect |
| AWS_REGION / CONNECT_INSTANCE_ID / CONNECT_ASSISTANT_ID | Region and IDs for the lab instance and assistant |
| POLICY_S3_PREFIX / LOST_CARD_POLICY_URI | Approved S3 directory URI ending in a slash, and full URI of the reviewed lost-card document |
| GATEWAY_URL / WORKFLOW_TARGET | Dedicated gateway HTTPS MCP endpoint and target name, e.g. bank-workflows |
| SUPPORT_DB | Path to the persistent request ledger |
| HOST_SIGNING_SECRET | Server-side secret of at least 32 random bytes shared with the authenticated host token issuer |
| SALESFORCE_HOST_ORIGIN | Exact HTTPS origin of the Salesforce console embedding the panel |

Deploy the [Lightning component](../salesforce/lwc/bankingContactPanel) and set its panelUrl in Lightning App Builder. Add the HTTPS panel domain to Salesforce Trusted URLs for frames. The trusted host obtains the rep identity, active contact and opaque card reference from its authenticated integration. It mints an HS256 JWT on its server with issuer `banking-support-host`, audience `banking-contact-panel`, `iat`, `exp` (lifetime at most 300 seconds), `sub` (Connect agent ID), `contact_id`, `card_ref`, and assigned `permissions` (subset of START_IVR and BLOCK_CARD). Keep the signing key on the server. The bank-specific mapping from a rep/contact to a permitted card is supplied by the host. The panel cannot register its own role or card.

From the authenticated parent, call the Lightning component's public `setContact({contactId, token})` on assignment and token refresh, and `setContact(null)` on transfer/disconnect. Only the configured parent origin and the exact iframe can exchange context; tokens are never placed in URLs. For a same-origin host, call `window.bankingContactPanel.open({contactId, getToken})` after the banking-panel-ready event, then `close()` on contact end. A connect-mode request without valid host context fails closed.

## 4. Validate an assigned call

Check for cited guidance, Authenticate, simulated positive verification, explicit rep confirmation, and a terminal bank result. End or transfer the call before a click and check that access is denied. Try the pending and failed mock outcomes in the README. A pending operation can be reconciled by operation ID even when its original response is lost. The client interface for a real IVR, card mutation, and final Salesforce payload is intentionally left for the bank's contract.
