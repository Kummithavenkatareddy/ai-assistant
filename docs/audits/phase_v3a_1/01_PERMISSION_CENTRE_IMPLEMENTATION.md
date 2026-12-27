# Phase V3-A.1 — Permission Centre Implementation Report

## 1. Objective & Architecture
Extended the existing Phase V3-A `PySide6` (`6.11.2`) floating desktop dock with a **unified Permission Centre** matching the owner reference mockup (`media_1798345332057_4bc90cbe.png`) — **zero new permission managers, approval databases, agents, orchestrators, or backend runtimes**.

## 2. UI Components Added (`ui/floating_dock.py`)
- **Compact Pill Shield Trigger:** subtle `|` divider + monochrome shield-check vector icon (gray when `0`, amber `#F59E0B` when `>= 1`) + amber numeric pill badge (`3`) + expand/collapse chevron (`^`/`v`). Tooltip displays exact unresolved request count (`"3 pending requests"` / `"No pending requests"`).
- **Non-Intrusive Arrival:** never auto-expands the panel when requests arrive; deduplicates request IDs (`_announced_request_ids`) so the same request is never repeatedly announced.
- **Expandable `Pending requests` Panel (`440px` wide, scrollable):**
  - Header: `Pending requests` / `N waiting` / `×` close (closing **never** dismisses or resolves requests).
  - Empty state: `No pending requests`.
  - Emergency-stop banner: red banner + disabled primary (`Allow once` / `Approve once` / `Completed & Resume`) buttons when `emergency_stopped=True`.
  - **`_PendingRequestCard`:** displays exact authoritative fields (type icon + label, bold task label, sanitized description, scope/suspension line, dual full-width pill buttons — **`Deny` / `Allow once`**, **`Deny` / `Approve once`**, **`Cancel task` / `Completed & Resume`**). **Zero `Approve All` control anywhere.**
  - **No optimistic removal:** buttons lock immediately on click and the card only clears after successful backend acknowledgement (`POST /api/dock/pending-requests/resolve`).
- **Capture Exclusion & Passive Focus:** `WDA_EXCLUDEFROMCAPTURE=0x11` verified live on expanded panel (`excl=True, affinity=0x11`); passive `WS_EX_NOACTIVATE` preserved.
