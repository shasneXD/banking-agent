# Card blocking procedure (fictional training policy)

In this fictional demo, requests to cancel or block a credit or debit card use the same Block Card workflow. A lost or stolen card also uses this workflow. Verify the caller using the approved IVR and confirm the specific card and requested block. If the caller is asking about a payment, an application, or what would happen if they cancelled, ask for clarification. Report that the card was blocked only when the workflow confirms it.

## After verification

Confirm which card the caller wants blocked and ask them to confirm the request. Check the confirmation box, then select Block Card.

## Scope

Use this procedure for a clearly identified fictional credit or debit card that the caller reports lost or stolen, or expressly asks to block or cancel. The training action applies to one card. Route account freezes, replacement arrangements, disputed transactions and questions about cards to the relevant training support path. Clarify whether a caller asking about cancellation wants information or requests the action.

## Eligibility and checks

- Identify the card the caller means using the reference displayed in the simulated workspace. Ask for clarification if the caller refers to several cards or products.
- Wait for a current **Authenticated** result from the approved IVR on this contact. Treat verification and customer confirmation as separate checks.
- After authentication, confirm both the card reference and the request to block it. Keep full card numbers, security codes, PINs and passwords out of the transcript and case notes.
- Ask whether the caller also noticed an unfamiliar transaction. Refer any concern through the simulated fraud path.

## Representative workflow

1. Acknowledge the concern and confirm whether the caller is reporting a lost or stolen card or asking to block a card.
2. Select **Authenticate** and wait for the IVR to return a result. Use the approved verification route if the result fails or expires.
3. State which displayed fictional card the request will apply to. Ask the caller to confirm that card and the block.
4. When the caller confirms and the action is available, check the confirmation box and select **Block Card** once.
5. Read the workflow status and explain the result before closing the simulated contact.

## Escalation

Refer reports of unrecognised transactions, stolen credentials or coercion to the simulated fraud queue. Ask the training supervisor to review conflicting card references or requests spanning more than one card. Keep the request paused while the target or the caller's instruction remains unclear.

## Outcome and case record

Record the fictional card reference, the caller's confirmation, the outcome and any referral. Report a completed mock block and include its receipt only for **Confirmed**. Describe **Pending** as awaiting confirmation and reconcile it using the current contact status. Report **Failed** as a workflow failure and use the training exception route for follow-up.
