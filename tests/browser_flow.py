"""Browser + HTTP + MCP acceptance test. Run after building the React panel."""
from contextlib import closing
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from uuid import UUID

import httpx
from playwright.sync_api import expect, sync_playwright


TRANSCRIPTS = {
    "BLOCK_CARD": "I lost my debit card. Please block it.",
    "BLOCK_ACCOUNT": "There's a transfer I don't recognize. Could you lock my checking account right away?",
    "CHANGE_PHONE": "I want to add a new phone number",
    "CHANGE_EMAIL": "My contact details are out of date. Please update my e-mail address.",
}
ACTIONS = tuple(TRANSCRIPTS)
CREDIT_CARD_CANCELLATION = ("BLOCK_CARD", "I want to cancel my credit card")
UNSUPPORTED_TRANSCRIPTS = (
    "I'd like to ask about branch hours.",
    "Please freeze my bank account and update my mobile number.",
    "I want to add a second phone number.",
)
UNSUPPORTED_CANCELLATIONS = (
    "I don't want to cancel my credit card.",
    "What happens if I cancel my credit card?",
    "Please cancel my credit card and update my email address.",
    "I want to pay my credit card bill.",
)
NEXT_STEPS = {
    "BLOCK_CARD": (
        "Confirm which card the caller wants blocked and ask them to confirm the request. "
        "Check the confirmation box, then select Block Card.",
        "policies/lost-debit-card.md",
    ),
    "BLOCK_ACCOUNT": (
        "Confirm that the caller wants to block training-account-0291. Explain that the block applies to the account. "
        "After the caller confirms, check the confirmation box and select Block Account.",
        "policies/block-account.md",
    ),
    "CHANGE_PHONE": (
        "Read back +1 202-555-0148 to the caller. "
        "After they confirm it, check the confirmation box and select Change Phone Number.",
        "policies/change-phone-number.md",
    ),
    "CHANGE_EMAIL": (
        "Read back updated-contact@example.com to the caller. "
        "After they confirm it, check the confirmation box and select Change Email Address.",
        "policies/change-email-address.md",
    ),
}


def port():
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def contact_flow(page, url, verification, result, action, transcript):
    page.goto(url)
    expect(page.get_by_role("combobox")).to_have_count(0)
    transcript_field = page.get_by_label("Simulated caller transcript")
    start = page.get_by_role("button", name="Start simulated contact")
    expect(transcript_field).to_have_value("")
    expect(start).to_be_disabled()
    transcript_field.fill("  \n \t")
    expect(start).to_be_disabled()
    transcript_field.fill(transcript)

    with page.expect_request(lambda req: req.url.endswith("/api/demo/contact") and req.method == "POST") as created:
        start.click()
    request = created.value.post_data_json
    contact_id = request["contact_id"]
    assert str(UUID(contact_id)) == contact_id
    assert request["transcript"] == transcript
    expect(page.get_by_text(transcript, exact=True)).to_be_visible()
    expect(page.get_by_text("Approved policy", exact=True)).to_be_visible()

    token = page.evaluate("JSON.parse(sessionStorage.getItem('training-contact')).token")
    headers = {"Authorization": f"Bearer {token}"}
    state = page.request.get(url + "/api/contact", headers=headers).json()
    procedure = state["procedure"]
    assert procedure["action"] == action
    assert procedure.get("confirmation_id") is None
    assert state["next_step"] is None
    if action == "BLOCK_CARD":
        assert procedure["label"] == "Block Card"
        expect(page.get_by_text("Card blocking procedure (fictional training policy)", exact=True)).to_be_visible()
    verify = page.get_by_role("button", name="Authenticate", exact=True)
    next_step = page.get_by_role("region", name="Next step after verification")
    action_group = page.get_by_role("group", name="Requested action")
    expect(action_group.get_by_role("heading", name=procedure["procedure_name"], exact=True)).to_be_visible()
    submit = action_group.get_by_role("button", name=procedure["label"], exact=True)
    confirmation = action_group.get_by_role("checkbox", name=procedure["confirmation"])
    expect(action_group.get_by_role("button")).to_have_count(1)
    expect(verify).to_be_enabled()
    expect(submit).to_be_disabled()
    expect(confirmation).to_be_disabled()
    expect(next_step).to_have_count(0)
    if procedure.get("preview"):
        expect(action_group.get_by_text(procedure["preview"], exact=True)).to_be_visible()

    body = {"action": action, "contact_id": contact_id, "card_ref": state["card_ref"],
            "verification_id": None, "confirmed": True}
    early = page.request.post(url + "/api/contact/actions", headers=headers, data=body)
    assert early.status == 409
    with page.expect_request(lambda req: req.url.endswith("/api/contact/actions") and req.method == "POST") as started:
        verify.click()
    assert started.value.post_data_json["action"] == "START_IVR"
    assert "confirmation_id" not in started.value.post_data_json
    expect(page.get_by_role("status").first).to_have_text("Pending")
    expect(next_step).to_have_count(0)
    if verification == "failed":
        expect(page.get_by_role("status").first).to_have_text("Failed")
        expect(submit).to_be_disabled()
        expect(next_step).to_have_count(0)
        return

    expect(page.get_by_role("status").first).to_have_text("Authenticated")
    expect(submit).to_be_disabled()
    text, policy_uri = NEXT_STEPS[action]
    expect(next_step.get_by_text(text, exact=True)).to_be_visible()
    expect(next_step.get_by_text("Approved policy", exact=True)).to_be_visible()
    expect(next_step.get_by_text(policy_uri, exact=True)).to_be_visible()
    authenticated = page.request.get(url + "/api/contact", headers=headers).json()
    assert authenticated["next_step"] == {"action": action, "text": text,
                                            "source": "Approved policy", "policy_uri": policy_uri}
    body["verification_id"] = authenticated["verification_id"]
    confirmation_id = authenticated["procedure"]["confirmation_id"]
    assert len(confirmation_id) == 64
    cross_action = next(other for other in ACTIONS if other != action)
    mismatch = page.request.post(url + "/api/contact/actions", headers=headers, data={**body, "action": cross_action})
    assert mismatch.status in (403, 409)
    unconfirmed = page.request.post(url + "/api/contact/actions", headers=headers, data={**body, "confirmed": False})
    assert unconfirmed.status == 422
    assert page.request.post(url + "/api/contact/actions", headers=headers, data=body).status == 409
    confirmation.check()
    with page.expect_request(lambda req: req.url.endswith("/api/contact/actions") and req.method == "POST") as submitted:
        submit.click()
    assert submitted.value.post_data_json == {**body, "confirmation_id": confirmation_id}
    expect(action_group.get_by_role("status")).to_have_text("Pending")
    page.reload()
    expect(action_group.get_by_role("status")).to_have_text(result.capitalize())
    settled = page.request.get(url + "/api/contact", headers=headers).json()["action_status"]
    assert settled["status"] == result
    if result == "confirmed":
        assert settled["receipt_id"]
        expect(action_group.get_by_text(f"Workflow receipt · {settled['receipt_id']}", exact=True)).to_be_visible()
        if action == "BLOCK_CARD":
            expect(action_group.get_by_text("The simulated bank workflow confirmed the block.", exact=True)).to_be_visible()
    else:
        assert settled["receipt_id"] is None
        expect(action_group.get_by_text("Workflow receipt ·", exact=False)).to_have_count(0)

    unsupported_transcripts = UNSUPPORTED_TRANSCRIPTS
    if (action, transcript) == CREDIT_CARD_CANCELLATION:
        unsupported_transcripts += UNSUPPORTED_CANCELLATIONS
    for unsupported in unsupported_transcripts:
        page.get_by_role("button", name="New training call").click()
        expect(transcript_field).to_have_value("")
        expect(start).to_be_disabled()
        transcript_field.fill(unsupported)
        start.click()
        expect(page.get_by_role("status").first).to_have_text("Not started")
        expect(page.get_by_text("No approved policy matched this simulated contact.", exact=True)).to_be_visible()
        expect(action_group).to_have_count(0)
        expect(verify).to_have_count(0)
        expect(next_step).to_have_count(0)


def procedure_metadata_flow(page, url):
    # Exercise UI states independently of the recommendation provider.
    procedure = None
    status = "not_started"
    receipt = "fixture-receipt"

    def serve_state(route):
        state = route.fetch().json()
        state.update(procedure=procedure, verification="authenticated", verification_id="fixture-proof",
                     allowed_actions=["BLOCK_CARD"], next_step=None,
                     action_status={"status": status, "receipt_id": receipt if status == "confirmed" else None})
        route.fulfill(json=state)

    def serve_guidance(route):
        advice = route.fetch().json()
        advice["guidance"]["model_suggestion"] = {"action": "CHANGE_PHONE", "label": "Change Phone Number",
                                                    "source": "Fixture model", "text": "Undisplayed model prose"}
        route.fulfill(json=advice)

    page.route(url + "/api/contact", serve_state)
    page.route(url + "/api/contact/guidance", serve_guidance)
    page.goto(url)
    page.get_by_label("Simulated caller transcript").fill(TRANSCRIPTS["BLOCK_CARD"])
    page.get_by_role("button", name="Start simulated contact").click()
    expect(page.get_by_role("status").first).to_have_text("Authenticated")
    expect(page.get_by_text("Approved policy", exact=True)).to_be_visible()
    suggestion = page.get_by_role("region", name="Model suggestion (advisory)")
    expect(suggestion.get_by_text("Change Phone Number", exact=True)).to_be_visible()
    expect(suggestion.get_by_text("Fixture model", exact=True)).to_be_visible()
    expect(suggestion.get_by_role("button")).to_have_count(0)
    expect(page.get_by_text("Undisplayed model prose", exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="Change Phone Number", exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="Authenticate", exact=True)).to_have_count(0)
    group = page.get_by_role("group", name="Requested action")
    expect(group).to_have_count(0)

    procedure = {"action": "BLOCK_CARD", "procedure_name": "Fixture procedure",
                 "label": "Fixture action", "confirmation": "First confirmation copy", "preview": None}
    expect(group.get_by_role("heading", name="Fixture procedure", exact=True)).to_be_visible()
    action = group.get_by_role("button", name="Fixture action", exact=True)
    first = group.get_by_role("checkbox", name="First confirmation copy", exact=True)
    expect(first).to_be_disabled()
    expect(action).to_be_disabled()
    procedure = {**procedure, "confirmation_id": "a" * 64}
    expect(first).to_be_enabled()
    first.check()
    expect(action).to_be_enabled()
    procedure = {**procedure, "confirmation_id": "b" * 64}
    expect(first).not_to_be_checked()
    expect(action).to_be_disabled()
    first.check()
    procedure = {**procedure, "confirmation": "Revised confirmation copy"}
    revised = group.get_by_role("checkbox", name="Revised confirmation copy", exact=True)
    expect(revised).to_be_visible()
    expect(revised).not_to_be_checked()
    expect(action).to_be_disabled()
    procedure = {**procedure, "confirmation": "First confirmation copy"}
    expect(first).to_be_visible()
    expect(first).not_to_be_checked()

    procedure = {"action": "BLOCK_CARD", "read_only": True}
    status = "pending"
    expect(group.get_by_role("heading", name="Recorded action", exact=True)).to_be_visible()
    expect(group.get_by_role("status")).to_have_text("Pending")
    expect(group.get_by_role("button")).to_have_count(0)
    expect(group.get_by_role("checkbox")).to_have_count(0)
    status = "confirmed"
    expect(group.get_by_role("status")).to_have_text("Confirmed")
    expect(group.get_by_text(f"Workflow receipt · {receipt}", exact=True)).to_be_visible()


def scenario(browser, verification, result, cases, *, check_metadata=False):
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        api_port, mcp_port = port(), port()
        env = {**os.environ, "SUPPORT_PORT": str(api_port), "MCP_PORT": str(mcp_port),
               "SUPPORT_DB": str(root/"actions.db"), "MOCK_BANK_DB": str(root/"bank.db"),
               "GATEWAY_URL": "", "SUPPORT_KNOWLEDGE_MODE": "local",
               "MOCK_DELAY_SECONDS": "0.5", "MOCK_VERIFICATION_RESULT": verification,
               "MOCK_BLOCK_RESULT": result, "MOCK_ACTION_RESULT": result}
        url = f"http://127.0.0.1:{api_port}"
        with open(root/"log", "w") as log:
            proc = subprocess.Popen([sys.executable, "-m", "support.demo"], env=env, stdout=log, stderr=log)
            try:
                for _ in range(100):
                    try:
                        config = httpx.get(url + "/api/config", trust_env=False)
                        if config.is_success:
                            break
                    except httpx.ConnectError:
                        time.sleep(.1)
                else:
                    raise RuntimeError((root/"log").read_text())
                for action, transcript in cases:
                    page = browser.new_page()
                    try:
                        contact_flow(page, url, verification, result, action, transcript)
                        outcome = result if verification == "authenticated" else "not submitted"
                        print(f"Passed browser flow: {transcript!r} → {action}, "
                              f"verification={verification}, action={outcome}, premature action HTTP 409")
                    finally:
                        page.close()
                if check_metadata:
                    page = browser.new_page()
                    try:
                        procedure_metadata_flow(page, url)
                        print("Passed browser metadata flow: advisory isolation, confirmation binding, read-only receipt")
                    finally:
                        page.close()
            finally:
                # SIGINT lets uvicorn release its child process through the demo launcher's finally clause.
                import signal
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=15)


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BINARY"), headless=True)
        try:
            scenario(browser, "authenticated", "confirmed", (*TRANSCRIPTS.items(), CREDIT_CARD_CANCELLATION),
                     check_metadata=True)
            scenario(browser, "authenticated", "failed", (
                ("BLOCK_CARD", TRANSCRIPTS["BLOCK_CARD"]), ("BLOCK_ACCOUNT", TRANSCRIPTS["BLOCK_ACCOUNT"]),
                CREDIT_CARD_CANCELLATION,
            ))
            scenario(browser, "failed", "pending", (("CHANGE_EMAIL", TRANSCRIPTS["CHANGE_EMAIL"]), CREDIT_CARD_CANCELLATION))
        finally:
            browser.close()
