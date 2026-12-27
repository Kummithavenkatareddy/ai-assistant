# Phase V4.3 — WhatsApp Live Composition Closure

**Status:** Broken gateway import fixed and verified in unit tests; live OVMS rewrite & self-chat send pending owner retest (OVMS `8101` stopped during this turn).  
**Privacy:** Private contact names and outgoing message texts are redacted in logs and routine diagnostics.

---

## 1. Exact Root Cause (`req_136dfe3b`)

At `2026-12-27 22:30:22,171`, `logs/sam.log.1` logged:
```text
[DEBUG] (message_formatter.py:257): [MessageFormatter] LLM rewrite unavailable
(cannot import name 'get_llm_gateway' from 'providers.llm.gateway'); using deterministic fallback.
```
Because `providers/llm/gateway.py` exports functional `generate_chat(...)` (not `get_llm_gateway()`), every single rewrite silently fell back to deterministic punctuation (`"hess late"` → `"Hess late."`).

## 2. Fix Applied ([message_formatter.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/whatsapp/message_formatter.py))

- Calls `providers.llm.gateway.generate_chat(messages=[{"role": "system", ...}, {"role": "user", ...}], role="chat", max_tokens=96, temperature=0.0)` directly.
- Uses the exact owner-specified composition system instruction (fix obvious spelling typos and unambiguous STT mistakes while preserving meaning, pronouns, facts, names, numbers, dates, commitments, tone, and language; do not add information; return only the outgoing message).
- Preserves `validate_rewrite()` guardrails (rejects empty, wrapper chatter, length drift `<0.45x` or `>2.4x`, changed digits, invented URLs/emails).
- Preserves `exact=True` verbatim directives and non-ASCII/non-English scripts cleanly.
- Logs sanitized **INFO/WARNING** diagnostics only (no private message content!):
  `composition_mode`, `provider`, `validation`, `changed`, `dur_ms`, `fp` (12-char SHA-256 fingerprint), and `fallback_reason`.
- Preserves all V4.2 fail-closed authorization integrity checks (composition runs strictly **before** approval binding; zero post-approval rewriting).

## 3. Automated Test Evidence

- `test_whatsapp_message_formatter_calls_generate_chat_not_missing_get_llm_gateway` — **PASSED** (`"hess late"` → `"He's late."`, `mode="LLM_REWRITE"`, `provider="providers.llm.gateway.generate_chat"`, system role verified).
- All V4.2 authorization integrity tests (`test_v4_2_closure.py`, `test_whatsapp_confirmation_integrity.py`, `test_whatsapp_confirmation_resumption.py`) — **PASSED**.
- **Honest gap:** Real local OVMS inference (`"i'll come late due to meetong"`, `"hess late"`, `"i wont comming today"`, `"tommorow we will discus abt project"`, Telugu/mixed) and owner-authorized self-chat contextual reply deny/approve remain **pending live OVMS retest**.
