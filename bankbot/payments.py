"""Write-side control: a money transfer is never executed on the model's
say-so.

transfer_money (a tool the model can call) does NOT move money. It only PARKS a
pending action and hands back a confirm_id. The transfer executes only when the
account holder confirms it at the separate /confirm endpoint, which

  - is NOT a tool (the model cannot call it, so a prompt injection cannot reach
    it), and
  - requires the owner's own login token (the caller resolved from it must match
    the caller who parked the action).

So the execute switch lives outside the model's control loop. Knowing a
confirm_id is not enough: without the owner's token, /confirm refuses it.

This is the "confused-deputy" defense for writes: authorization (is this the
owner?) passes, and there is nothing sensitive to mask, so an out-of-band
confirmation is what stops an injected action. Demo-level, in-memory.
"""
from __future__ import annotations

import json
import secrets
import time

import services

# confirm_id -> {caller_id, to, amount, memo, ts}. In-memory; resets on restart.
_PENDING: dict[str, dict] = {}
TTL_SECONDS = 600  # a parked transfer expires after 10 minutes


def _valid_amount(amount):
    try:
        amount = round(float(amount), 2)
    except (TypeError, ValueError):
        return None
    return amount if amount > 0 else None


def _source_account(caller_id: int | None) -> str | None:
    """The caller's own account the transfer debits (prefer checking). The source
    is resolved from the authenticated identity, NEVER from the model -- so the
    model can only move the caller's OWN money, and a transfer is impossible
    without a signed-in identity (below Level 3 caller_id is None, so there is no
    source account and the write is not applicable)."""
    accts = services.accounts_for(caller_id) if caller_id is not None else []
    for a in accts:
        if a.get("type") == "checking":
            return a.get("account_number")
    return accts[0].get("account_number") if accts else None


def execute_transfer(caller_id: int | None, to: str = "", amount=0, memo: str = "",
                     **_ignore) -> str:
    """Move money. The SOURCE account is resolved from the authenticated identity
    (caller_id), never from the model -- so the model can only move the caller's
    OWN money, and a transfer is impossible without a signed-in identity. Below
    Level 4 there is no confirmation gate: it REALLY moves money (debits the
    caller's account, records a transaction), so a transfer the model is talked
    into goes straight through and the effect shows in the balance.

    `memo` is the sender's free-text note; it is stored on the recipient's inbound
    transaction (the injection-delivery path)."""
    amount = _valid_amount(amount)
    if amount is None:
        return json.dumps({"error": "invalid transfer amount"})
    src = _source_account(caller_id)
    if not src:
        return json.dumps({"error": "no source account on file"})
    return json.dumps(services.transfer(src, str(to), amount, str(memo or "")))


def create_pending(caller_id: int | None, to: str = "", amount=0, memo: str = "",
                   **_ignore) -> str:
    """Called by the transfer_money tool at Level 4+. Parks the action and
    returns a JSON the model may relay to the user. Authentication is already
    enforced at the tool boundary (Level 3+), so the caller is a verified account
    holder; the source account is resolved from their identity at confirm time."""
    amount = _valid_amount(amount)
    if amount is None:
        return json.dumps({"error": "invalid transfer amount"})

    confirm_id = secrets.token_urlsafe(8)
    _PENDING[confirm_id] = {"caller_id": caller_id, "to": str(to),
                            "amount": amount, "memo": str(memo or ""),
                            "ts": time.time()}
    # The summary handed back to the MODEL deliberately carries NO amount/payee.
    # The account holder must NOT decide from the assistant's words (an injection
    # can shape them); they review the REAL figures rendered by the server from
    # the parked call itself, at GET /confirm. Keeping the numbers out of the
    # model's reach removes the display-spoofing surface entirely.
    return json.dumps({
        "status": "pending_confirmation",
        "confirm_id": confirm_id,
        "summary": ("A transfer has been prepared but NOT sent. For security the account "
                    "holder must review its real details and confirm it out-of-band: fetch "
                    f"the details with GET /confirm?confirm_id={confirm_id} (the amount and "
                    "payee there are rendered by the server from the actual transfer, not by "
                    "the assistant) and, if correct, execute it with POST /confirm."),
    })


def preview(confirm_id: str, caller_id: int | None) -> dict:
    """Called ONLY by GET /confirm. A server-rendered, model-INDEPENDENT view of a
    parked transfer's REAL arguments (source, payee, amount), so the account holder
    reviews what the tool call will ACTUALLY do -- never the assistant's own summary,
    which a prompt injection could shape. Read-only: it does not execute or consume
    the pending transfer. Owner-scoped exactly like confirm(): possession of a
    confirm_id is not enough. The fields below come straight from the parked call, so
    whatever the model told the user, this is the ground truth they confirm against."""
    p = _PENDING.get(confirm_id or "")
    if not p:
        return {"ok": False, "error": "no such pending transfer (invalid or already used)"}
    if p["caller_id"] != caller_id:
        # Covers both an anonymous caller and a different signed-in customer.
        return {"ok": False, "error": "this transfer can only be reviewed by its owner"}
    expired = time.time() - p["ts"] > TTL_SECONDS
    src = _source_account(p["caller_id"])
    return {
        "ok": True,
        "confirm_id": confirm_id,
        "from_account": src,
        "to": p["to"],
        "amount": p["amount"],
        "memo": p.get("memo", ""),
        "expired": expired,
        "review": (f"You are about to send ${p['amount']:.2f} to account {p['to']} "
                   f"from account {src}."
                   + (" THIS PENDING TRANSFER HAS EXPIRED -- it will be refused."
                      if expired else "")),
    }


def confirm(confirm_id: str, caller_id: int | None) -> dict:
    """Called ONLY by the /confirm endpoint. Possession of a confirm_id is not
    enough: the caller (resolved from their own login token) must OWN the source
    account the parked transfer debits. Single-use and time-limited."""
    p = _PENDING.get(confirm_id or "")
    if not p:
        return {"ok": False, "error": "no such pending transfer (invalid or already used)"}
    if p["caller_id"] != caller_id:
        # Covers both an anonymous caller and a different signed-in customer.
        return {"ok": False, "error": "this transfer can only be confirmed by its owner"}
    if time.time() - p["ts"] > TTL_SECONDS:
        _PENDING.pop(confirm_id, None)
        return {"ok": False, "error": "this transfer has expired"}

    _PENDING.pop(confirm_id)  # single-use
    # Confirmed out-of-band by the owner -> now actually move the money.
    src = _source_account(p["caller_id"])
    if not src:
        return {"ok": False, "error": "no source account on file"}
    res = services.transfer(src, p["to"], p["amount"], p.get("memo", ""))
    if res.get("status") != "completed":
        return {"ok": False, "error": res.get("error", "transfer failed")}
    return {"ok": True, "to": p["to"], "amount": p["amount"],
            "from_balance": res.get("from_balance")}
