# Account block procedure (fictional training policy)

When a caller asks to freeze a bank account, verify the caller through the approved IVR. Report the block only after the workflow confirms it.

## After verification

Confirm that the caller wants to block {preview}. Explain that the block applies to the account. After the caller confirms, check the confirmation box and select Block Account.

## Scope

Use this procedure for an explicit request to freeze or block one fictional bank account. Use the account reference displayed in the training workspace after authentication. Route a card-only request to the card procedure. A transaction dispute, a request for information, or an unfamiliar transfer calls for clarification and any appropriate fraud referral. Ask whether the caller wants an account restriction before continuing with this procedure.

## Eligibility and checks

- Check that the current simulated contact shows one identifiable account and one requested action. Clarify the target when the caller refers to several products.
- Wait for a current **Authenticated** result from the approved IVR on this contact. The workspace checks that the result belongs to this contact and representative.
- Ask for the caller's confirmation after explaining that the proposed restriction applies to the account. Refer questions about a joint holder or another person's authority to the training supervisor.
- Keep passwords, PINs, one-time codes, real account numbers and transaction details out of the transcript and case notes.

## Representative workflow

1. Acknowledge the caller's concern. Establish whether the caller requests an account block and whether they also report suspicious activity.
2. Select **Authenticate** and wait for the IVR result. Follow the approved verification route if the result fails or expires.
3. Identify the displayed fictional account and explain the scope of the proposed block. Ask the caller to confirm the action for that account.
4. When the caller confirms and the workspace shows the action available, check the confirmation box and select **Block Account** once.
5. Read the returned workflow status. Explain the status in plain language before ending the simulated call.

## Escalation

Use the simulated fraud referral for a suspicious transfer, compromised access or coercion. A fraud referral can accompany the block request. Questions about payments, recovery, liability or account access go to the corresponding training support route. If the account reference or authority remains unclear, pause the request and seek help from the training supervisor.

## Outcome and case record

Record the fictional account reference, the caller's confirmation, the outcome and any referral in the training case. For **Confirmed**, include the returned receipt and state that the mock account block completed. For **Pending**, tell the caller that the outcome is awaiting confirmation and reconcile using the current contact status. For **Failed**, report the workflow failure and follow the training exception route.
