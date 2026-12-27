# Phase V4.2 — Message Composition & Recipient Binding

**Status:** Implemented and regression-verified (`100 passed in 65.63s`).  
**Git Base:** `a3600c8` (all edits uncommitted).

---

## 1. Why the Owner's Typo Was Sent Uncorrected

In `req_b1fa8a98`, the input contained `"i'll come late due to meetong"`. Audit confirmed:
- `capabilities/whatsapp/message_formatter.py` (`MessageFormatter`) existed, but **zero production modules imported or called it**.
- `orchestration/planning/planner.py` lines 123–124 extracted `m.group(2).strip()` verbatim and passed it straight to `whatsapp.send_message`.

---

## 2. Integrated Composition Pipeline (Strictly Pre-Approval)

1. **Directive Extraction (`orchestration/planning/planner.py`):**
   - Passes `exact` (from `MessageFormatter.detect_directives(goal)`) and `original_goal` into `whatsapp.send_message` args without adding planning LLM latency.
2. **Pre-Authorization Composition (`capabilities/whatsapp/message_formatter.py`):**
   - Added `MessageFormatter.compose_outgoing_message(raw_text, *, instruction="", exact=False, style=None, language=None, llm_gateway=None, allow_llm_rewrite=True)` and `validate_rewrite(original, rewritten)`.
   - **Directive handling:**
     - `exact=True` / `"send exactly this"` / `"verbatim"` / `"don't rewrite"` → returns text verbatim (`mode="EXACT"`).
     - Non-ASCII scripts (e.g., Telugu) or non-English language directive → preserved cleanly without English rewrites (`mode="PRESERVE_SCRIPT"`).
     - Otherwise runs deterministic cleanup (`format_message()`) and, when allowed (non-`TESTING=1` or injected `llm_gateway`), asks the existing local LLM gateway to fix typos/grammar while preserving exact meaning, names, numbers, and commitments.
   - **Safety validation (`validate_rewrite()`):** rejects empty outputs, wrapper chatter (`"Here is..."`, `"Message:"`), extreme length drift (`<0.45x` or `>2.4x`), altered digits, or invented URLs/emails — falling back to deterministic `format_message()` (`mode="DETERMINISTIC_FALLBACK"`).
3. **Binding Boundary (`capabilities/whatsapp/tools.py`):**
   - Runs **only** inside `prepare_for_authorization()` / pre-binding `_do_execute()` when `original_goal` is set and **no** confirmation record, capability, `approval_binding_hash`, `draft_only`, or `is_contextual_reply` is present.
   - **Zero post-approval rewriting:** once approved or resumed, outgoing text is immutable and checked byte-for-byte against `ConfirmationManager`, `ApprovalManager.approved_arguments`, and `approval_binding_hash`.

---

## 3. Direct Message vs. Contextual Reply Policy Matrix

| Scenario | Pre-Auth Resolution | Composition | `PermissionManager` Risk | Send Gate |
| --- | --- | --- | --- | --- |
| Direct new message, uniquely resolved individual, trusted source | Read-only discovery before policy | Auto-composed (unless `exact=True`) | `SAFE` | Sends after fresh active-chat verification |
| Ambiguous or unknown recipient | Read-only discovery | None | Stopped before send approval | Returns `AMBIGUOUS_CONTACT` / `UNKNOWN_CONTACT` (`sent=False`) |
| Group chat / bulk / broadcast | Read-only discovery | Pre-approval composition | `CONFIRMATION_REQUIRED` | Bound to resolved identity, `group_jid`, exact message |
| Contextual reply (`is_contextual_reply=True`) | Read-only discovery + read context | Draft populated without sending | `CONFIRMATION_REQUIRED` | Bound to resolved recipient, exact draft, `reply_context_hash`, `approval_binding_hash` |
| `draft_only=True` | Read-only discovery | Preserved as draft | `CONFIRMATION_REQUIRED` | Always returns `WAITING_FOR_CONFIRMATION`, `draft_ready=True`, `sent=False` |
| Untrusted origin (`WHATSAPP_MESSAGE`, etc.) / low STT conf (`<0.70`) | Read-only discovery | Pre-approval only | `CONFIRMATION_REQUIRED` | Never auto-sends |
| Post-approval mismatch (recipient / draft / `group_jid` / context hash) | Already resolved | Disabled | Fail closed | `RECIPIENT_MISMATCH` / `MESSAGE_MISMATCH` / `STALE_APPROVAL_BINDING` (`sent=False`) |

---

## 4. Known Limitation

- Full live contextual-reply GUI send and owner-authorized self-chat read-back were **not** executed automatically against the owner's personal WhatsApp account in this session (only synthetic/mock fixtures and live `req_b1fa8a98` log forensics). Owner self-chat retest instructions are included in [FINAL_HANDOVER.md](file:///c:/Users/kvred/projects/ai-assistant/docs/audits/phase_v4_2/FINAL_HANDOVER.md).
