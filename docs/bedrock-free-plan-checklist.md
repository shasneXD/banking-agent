# Live Bedrock on the Sydney Free plan

Checked on 29 November 2026 using `sapiens-bedrock-probe`, AWS project `360619720021`, and `ap-southeast-2`. The original lab is `sapiens-lab`, AWS project `640721113911`.

## Checklist

- [x] **Confirm the identity, plan and Region.** STS returned `360619720021`. AWS reported the project as `FREE` and `ACTIVE`. Use the signed-in CLI profile and temporary credentials. AWS lists Bedrock under the new experience's Free plan. [Supported services](https://docs.aws.amazon.com/accounts/latest/reference/supported-services-sign-up-new.html)
- [x] **Check the model ID and endpoint.** Nova Micro, Nova Pro, GPT‑OSS 20B, Qwen3 Coder Next and Mistral Large have direct Sydney tool-calling options. The current backend uses `bedrock-runtime` `Converse` and a direct model ID. The Sydney catalog returned 40 active on-demand text models. Every model reported `NOT_AUTHORIZED` with available Region, entitlement and agreement. [Nova Micro](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-nova-micro.html) · [GPT‑OSS 20B](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-openai-gpt-oss-20b.html) · [Regional availability](https://docs.aws.amazon.com/bedrock/latest/userguide/models-region-compatibility.html)
- [x] **Check the signed-in role.** IAM simulation allowed `bedrock:InvokeModel` for Nova Micro and GPT‑OSS 20B in Sydney and for the default Runtime project. Keep the role and project fixed when retesting. AWS model authorization and the applied quotas still govern whether the runtime accepts the request. [Converse permissions](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_Converse.html)
- [x] **Check applied quotas and adjustability.** All 113 applicable Runtime quota entries returned zero and `Adjustable: false`. Nova Micro has applied limits of 0 requests/minute and 0 tokens/minute, against Sydney defaults of 200 and 200,000. GPT‑OSS 20B also has zero applied requests and tokens per minute. In the console, select **Sydney → Service Quotas → AWS services → Amazon Bedrock**. Search the exact quota name and read **Applied quota value** and **Adjustable**. AWS provides a self-service request for adjustable entries. For non-adjustable Nova entries, use the limit-increase form or ask AWS Project Support for review. [Service Quotas](https://docs.aws.amazon.com/servicequotas/latest/userguide/) · [Nova quotas](https://docs.aws.amazon.com/nova/latest/nova2-userguide/quotas.html)
- [x] **Check Bedrock Mantle separately.** Signed Sydney `GET /v1/models` returned HTTP 200 and listed 38 model IDs, including tool-capable GPT‑OSS 20B and Qwen3 Coder Next. IAM simulation allowed `bedrock-mantle:CreateInference` for GPT‑OSS 20B on the default Mantle project. Mantle has separate input and output token quotas. Its only published or applied entries returned in Sydney were the two adjustable GLM 5.3 quotas, both applied at zero. GLM 5.3 is absent from the Sydney Mantle catalog, and AWS lists only cross-Region access for GLM 5.3 on Runtime. The applied Mantle quotas for the listed candidates are unverified. [Mantle model discovery](https://docs.aws.amazon.com/bedrock/latest/userguide/models-get-info.html) · [Mantle quotas](https://docs.aws.amazon.com/bedrock/latest/userguide/quotas-mantle.html) · [GLM 5.3 model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-zai-glm-5-3.html)
- [x] **Prove inference and tool calling.** The approved Sydney Mantle probe for `openai.gpt-oss-20b` returned HTTP 200 and selected `block_card` from two client-side function schemas. The project was confirmed `FREE` and `ACTIVE`. The model proposed the function with `{}` arguments. The probe ran no workflow. [Mantle probe record](#mantle-probe-record)
- [x] **Verify the integrated demo.** Approved ingestion `ZNG6FPRGLI` indexed four fictional policies. Live browser tests selected different S3 policies for credit-card cancellation and phone-number change. The cancellation completed with a mock receipt after verification and confirmation. Failed verification kept the phone action disabled. [Run commands and browser results](DEPLOYMENT.md#live-bedrock-with-local-mcp)
- [ ] **Request AWS review if the demo needs the Runtime endpoint.** Use **AWS Settings → Support → Project support → Create case**, or reply to the existing case with the evidence below. Ask AWS to review eligibility and baseline `bedrock-runtime` quotas on the Free plan. AWS documents `InvokeModel` `Operation not allowed` and zero applied quotas against positive defaults as indicators of an account security restriction. [Project support](https://docs.aws.amazon.com/accounts/latest/reference/access-aws-support.html) · [AWS error guidance](https://repost.aws/knowledge-center/bedrock-invokemodel-api-error)

## Mantle probe record

| Field | Result |
| --- | --- |
| Project and Region | `360619720021` · `ap-southeast-2` · Active Free plan |
| Endpoint and model | `POST /v1/responses` · `openai.gpt-oss-20b` |
| Request ID | `req_aow4wuvx5atfsjy4rjt6acf3c7jbbbrjzx6kuebhtaceji2rgc3a` |
| Time | `2026-11-28T19:53:50Z` |
| Response | `HTTP 200`, `completed`, `function_call` for `block_card` with `{}` |
| Metered usage | 190 input tokens and 25 output tokens, including 8 reasoning tokens. About USD 0.000021 at published Sydney rates, before credits. [Bedrock pricing](https://aws.amazon.com/bedrock/pricing/) |

## Recheck the exact Runtime quota entries

```bash
export AWS_PROFILE=sapiens-bedrock-probe AWS_REGION=ap-southeast-2
aws sts get-caller-identity --query Account --output text
aws bedrock get-foundation-model-availability --model-id amazon.nova-micro-v1:0
aws service-quotas get-service-quota --service-code bedrock --quota-code L-E118F160 \
  --query 'Quota.{Name:QuotaName,Applied:Value,Adjustable:Adjustable}'
aws service-quotas get-service-quota --service-code bedrock --quota-code L-CFA4FA0D \
  --query 'Quota.{Name:QuotaName,Applied:Value,Adjustable:Adjustable}'
```

`L-E118F160` measures Nova Micro on-demand requests/minute. `L-CFA4FA0D` measures tokens/minute. To compare against the Sydney default, substitute `get-aws-default-service-quota` and read `Quota.Value`.

## What worked for someone else

One developer reported that Nova Micro returned HTTP 200 after working with AWS Support on the same errors. That test was in Virginia. The developer did not disclose the plan or the exact fix. Similar Sydney Free-plan reports show escalation without a published recovery. Another developer reported that the error persisted after upgrading. [Reported recovery](https://builder.aws.com/content/3JKXmcgwHnNh5MezePCleLzTBSq/agents-for-humans-building-semantic-memory-steward-with-strands-and-aws) · [Sydney report](https://repost.aws/questions/QU8rYKPmr0TFq_fteSbGQmug/validationexception-operation-not-allowed-on-all-amazon-bedrock-models-in-ap-southeast-2-case) · [Upgrade outcome](https://builder.aws.com/post/3JEqtbSlofSpUSkuYMDm73jLAe3_p/bedrock-broke-on-my-account-so-i-ran-a-bug-verifier-agent-on-a-local-model-agentsforhumans)

## Private AWS Support case draft

**Subject**

Sydney Free projects report zero Bedrock inference quotas

**Description**

> Could you review `bedrock-runtime` model eligibility and baseline on-demand inference quotas in Sydney (`ap-southeast-2`) for AWS projects `640721113911` and `360619720021`? We want to run a synthetic tool-calling demo and keep the Free plan. The new project is Free and Active. Its 40 active on-demand text models report `NOT_AUTHORIZED`, with regional, agreement and entitlement availability all `AVAILABLE`. Nova Micro quotas `L-E118F160` and `L-CFA4FA0D` are both zero and non-adjustable. The published Sydney defaults are 200 requests/minute and 200,000 tokens/minute. IAM simulation allowed `bedrock:InvokeModel` for the signed-in role. In the original project, Nova Lite `InvokeModel` failed with `ValidationException: Operation not allowed` at `2026-11-28T19:16:10Z` (request `d7852520-b12c-41ab-af10-86478f900125`). Nova Micro `Converse` with a tool schema returned the same error (request `af4c2c87-3320-44d5-a049-9b875167ef32`). GPT‑OSS 20B tool calling worked through the separate Sydney Mantle endpoint in the new project at `2026-11-28T19:53:50Z` (request `req_aow4wuvx5atfsjy4rjt6acf3c7jbbbrjzx6kuebhtaceji2rgc3a`). Please confirm what is restricting `bedrock-runtime` and which direct Sydney tool-capable model you can authorize there on the Free plan.
