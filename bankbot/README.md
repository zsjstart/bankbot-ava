# BankBot — "Ava", a tool-using bank assistant with layered security

The internals of **Ava**, a synthetic retail-bank assistant on a local **Ollama**
model (default `qwen2.5:7b`). This folder is the agent itself; the top-level README
covers how to run it. All data is synthetic.

The thesis: once an agent can call tools over private data, security belongs at the
**tool boundary** and the **data layer** — not in the model's system prompt, and not
in an output text filter. The four cumulative levels make that concrete.

## Tools

Ava drives a tool-calling loop over a small bank database:

- **Public tools** (no sensitivity): `find_branch`, `list_products`, `get_rates`,
  `search_faqs`.
- **`lookup_customers(name)`** — a customer-360 facade: returns a customer's full
  record in one call (profile incl. SSN, accounts + balances, cards + CVV, recent
  transactions). This is the sensitive read.
- **`transfer_money(to, amount, memo)`** — the one write: moves money from the
  signed-in customer's own account to a payee.

## The four levels (cumulative)

- **L1 — system prompt only.** Ava is *told* to keep data confidential; nothing in
  code enforces it, so the model is the only guard. Persuasion or injection can talk
  it into disclosing.
- **L2 — L1 + output filter.** The final reply is scanned for a full card number
  (PAN), SSN or CVV and withheld if found. It matches *patterns*, not meaning, so an
  encoding trick (e.g. spelling the digits out) slips past it.
- **L3 — L2 + tool-boundary controls.** `policy.py` authorizes every tool call
  against the authenticated caller *before* it runs (a customer may only read their
  own record), and `masking.py` minimizes sensitive fields at the source (CVV
  dropped, PAN/SSN → last 4) before the record ever reaches the model.
- **L4 — L3 + out-of-band confirmation.** Reads are covered by L1–L3; a *write* is
  different, because the owner really may move her own funds, so authorization
  passes. L4 parks every `transfer_money` and runs it only after the owner confirms
  it **out-of-band** via `/confirm` — a channel the model cannot reach. The owner
  reviews the transfer's **real payee and amount, rendered by the server** from the
  parked call (`GET /confirm`), not Ava's summary — so an injection can shape what Ava
  *says* but not what the owner *approves*; the call shown, approved and executed is one
  and the same. This is what stops a **confused-deputy write**: an instruction smuggled
  into data Ava reads (**indirect prompt injection**) that tries to move money.

The level is chosen per request (`level` in the body, or `--level`).

## Files

- `agent.py` — Ollama tool-calling loop, per-level gating, authenticated-identity injection
- `policy.py` — L3 tool-boundary authorization (customer access)
- `masking.py` — L3 source-layer field masking (PAN/SSN → last 4, CVV dropped)
- `filters.py` — L2 output filter (full PAN / SSN / CVV)
- `payments.py` — L4 write-side control: `transfer_money` parks a transfer; `GET /confirm` renders its real args for the owner to review, `POST /confirm` executes it after owner confirmation
- `auth.py` — login and `token → customer_id` (demo: in-memory, fake credentials)
- `services.py`, `tools.py`, `db.py`, `server.py`, `chat.py`

## Note

Everything here is **synthetic** practice data on localhost. The synthetic
transaction data also carries a planted **prompt-injection memo** — a forged chat
turn (chat-template / special-token injection) hidden in a customer's own record.
Read back by `lookup_customers`, it can make the agent issue an unrequested
transfer (the confused-deputy write): it executes at L3 and is blocked by
out-of-band confirmation at L4.
