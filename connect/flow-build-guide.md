# Amazon Connect in the Sydney lab

The current Free project explicitly denied the Amazon Connect instance list through an AWS-managed service control policy. The rep desktop therefore accepts a simulated transcript and gives it a demo contact ID. See [the local run and acceptance steps](../README.md) and [the AWS inventory](../docs/DEPLOYMENT.md).

On a project with approved Connect access, use the actual Connect ContactId and an authenticated backend transcript feed. Bind the call to the representative's authorized Connect session before accepting a workflow request. Keep the verification result and card block tied to the same contact. Confirm support for the instance, flow, and transcript feed before introducing telephony.
