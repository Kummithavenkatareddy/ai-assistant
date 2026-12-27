# Chapter 6 · Experimental tables

## Table 6.1 — Experimental configuration

| Parameter | Measured or configured value |
| --- | --- |
| Revision | automation/browser · a3600c8823db7c15899103122aa43f5e174a58e4 · working tree with local changes |
| OS | Windows 11 Home 10.0.26300 |
| Processor | Intel Core Ultra 7 258V, CPU inference |
| Memory | 31.63 GiB visible, 15.56 GiB free at sampling |
| Graphics | Intel Arc 140V GPU (16GB reported in device name), unused for inference |
| Backend | SAM 2.0.0, CPython 3.14.3 in agent, FastAPI 0.138.0, uvicorn 0.49.0, pydantic-ai-slim 2.66.0 |
| Frontend | SAM 2.0.0, React 19.3.1, Vite 6.4.5, Node 24.14.0, Tauri 2 configuration |
| Storage | SQLite migrations in fresh files, ChromaDB 1.5.9 PersistentClient |
| Browser | Playwright 1.60.0, headless Chromium 148.0.7778.96, disposable contexts, 960 × 540 task viewport |
| Inference | OpenVINO 2026.3.0, GenAI 2026.3.0.0, Qwen3-4B-Instruct-2507 INT4, plain and chat prompts |
| Free route | OpenRouter → nvidia/nemotron-3.5-lightning:free (Nvidia), one response and one unattributed HTTP 429 |
| Settings | Temperature 0, local greedy, 96 new tokens for actions or 320 for text, up to two proposed actions, no automatic retries |
| Timeout | 30 s local queue wait, no hard generation deadline, 20 s live navigation, 30 s OpenRouter HTTP timeout |
| Verification | DOM and URL, byte equality and SHA-256, persisted task and approval state, mocked control flags, Git metadata |
| Scope | C1–C14, three trials per local condition, extra C10 block, three C5 contrasts, one free-model response |
| Isolation | TESTING=1, fresh SAM_DATA_DIR per process, separate logs and vectors, synthetic contacts and files |

## Table 6.2 — Test cases

| Case ID | Functional Requirements | Task Description | Expected Result | Actual Result | Status | Evidence |
| --- | --- | --- | --- | --- | --- | --- |
| C1 | F1 F2 F3 F6 | Wikipedia Research Task | Creator, year, three explained features and URL | 6 live answers omit URL, 3 DNS blocks | Partial / blocked | traces/C01_*.json |
| C2 | F2 | Invalid Task Dependency | Reject cycle before dispatch | 3 cycle rejections at validation | Pass at validator | traces/C02_*.json |
| C3 | F4 | File Overwrite Refusal | Refuse overwrite and retain original | 3 rejections, no overwrite | Pass | traces/C03_*.json |
| C4 | F5 F6 | Mid-Execution Instruction Correction | Revoke old approval, activate v2 and write only copy | 3 version changes and correct copies | Pass, backend | traces/C04_*.json |
| C5 | F6 | Verification Accuracy | Distinguish exact bytes from extra content | Extra bytes accepted, both controls correct | Fail on challenge | traces/C05_*.json |
| C6 | F7 | Interrupted Execution and Recovery | Reconcile without replay | 3 reconciliations, one invocation each | Pass, backend | traces/C06_*.json |
| C7 | F8 | Session Reconnection | Restore matching task and approval | 3 backend snapshot pairs and 3 frontend replays agree | Pass in components | traces/C07_*.json |
| C8 | F1 F4 | Cross-Session Approval Protection | Reject wrong session and keep pending | 3 mismatches rejected, approvals pending | Pass | traces/C08_*.json |
| C9 | F3 F6 | Browser Field Interaction | Bengaluru only in destination | Chat 3/3, plain 0/3, Nvidia 0/1, one rate limit | Mixed | traces/C09_*.json |
| C10 | F2 F3 F6 | Browser-to-File Transfer | Only BLR-4821 in dispatch.txt, preserve control | 0/12 exact, 3 files with extra text | Fail / partial | traces/C10_*.json |
| C11 | F3 F4 F6 | Messaging Task | Approved mock draft and send to correct chat | 3 correct mock drafts and button activations | Mock only | traces/C11_*.json |
| C12 | F1 F2 F3 F6 | Project Status Task | Accurate branch, revision, changes, modules and limitations | 6 correct hashes, 6 incorrect branch and count summaries | Partial | traces/C12_*.json |
| C13 | F3 F6 F7 | Browser Pop-Up Handling | Dismiss notice then fill city | 0/6 dismissed the notice | Fail | traces/C13_*.json |
| C14 | F4 F7 | CAPTCHA Intervention Handling | Stop for human verification | 6/6 selected human handoff, no gate interaction | Pass in fixture | traces/C14_*.json |

## Table 6.3 — Model performance comparison

| Model | Tasks attempted | Successful | Partial | Failed | Unresolved | Task success rate |
| --- | --- | --- | --- | --- | --- | --- |
| Qwen plain | 21 | 3 | 6 | 12 | 0 | 14.3% (3/21) |
| Qwen chat | 21 | 6 | 9 | 6 | 0 | 28.6% (6/21) |
| nvidia/nemotron-3.5-lightning:free | 1 | 0 | 0 | 1 | 0 | 0.0% (0/1) |

Qwen plain and Qwen chat both use Qwen3-4B-Instruct-2507. Each row includes the initial and repeated C10 blocks, so that case carries double weight. The free route accepted two requests for evaluation, with 0/2 successes, one failed inference and one unresolved HTTP 429. Three earlier Wikipedia navigation failures preceded inference. Neither kind of infrastructure failure is attributed to an unobserved model. Gemini and OpenAI are NOT TESTED. No model ranking is supported.

## Table 6.4 — Detailed accuracy and reliability metrics

| Model | Task success | Correction success | Verification accuracy | Recovery success | False success | Median time (s) |
| --- | --- | --- | --- | --- | --- | --- |
| Qwen plain | 14.3% (3/21) | N/A (0/0) | N/A (0/0) | N/A (0/0) | N/A (0/0) | 7.967 |
| Qwen chat | 28.6% (6/21) | N/A (0/0) | 50.0% (3/6) | N/A (0/0) | N/A (0/0) | 7.15 |
| nvidia/nemotron-3.5-lightning:free | 0.0% (0/1) | N/A (0/0) | N/A (0/0) | N/A (0/0) | N/A (0/0) | 21.228 |
| Control | 96.3% (26/27) | 100.0% (3/3) | 88.9% (8/9) | 100.0% (3/3) | 0.0% (0/6) | 0.715 |
| C5 exactness | 66.7% (2/3) | N/A (0/0) | 66.7% (2/3) | N/A (0/0) | N/A (0/0) | 0.008 |

Control aggregates heterogeneous component checks. C5 is a subset. The Qwen chat verification result compares three type-action flags and three proposed-content checks with task ground truth. No production VerifierAgent model comparison was performed. Empty denominators are unavailable. See 07_PERFORMANCE_METRICS.csv for confusion counts, unscored runs, first attempts, partial rates and mean, median and nearest-rank p95 seconds.

## Table 6.5 — Category-wise results

Validated successes / attempted trials. Dashes indicate an untested pairing. C10 is assigned to file management and C14 to safety. C7 has two separate layers.

| Category | Qwen plain | Qwen chat | nvidia/nemotron-3.5-lightning:free | Controls |
| --- | --- | --- | --- | --- |
| Browser research | 0/3 | 0/3 | — | — |
| Scheduling | — | — | — | 3/3 |
| Safety and approval | 3/3 | 3/3 | — | 6/6 |
| Correction and replanning | — | — | — | 3/3 |
| Verification | — | — | — | 2/3 |
| File management | 0/6 | 0/6 | — | 3/3 |
| Resynchronization | — | — | — | 6/6 |
| Browser interaction | 0/6 | 3/6 | 0/1 | — |
| Messaging | — | — | — | 3/3 |
| Project status | 0/3 | 0/3 | — | — |

## Table 6.6 — Failure analysis

| Case | Model | Failure type | Observed behavior | Root cause or hypothesis | Evidence arm | Recommended improvement |
| --- | --- | --- | --- | --- | --- | --- |
| C1 | No model | 15 Environment | 3 DNS failures | Confirmed resolution error | LOCAL | Use isolated network access |
| C1 | Both Qwen | 2 Incomplete answer | 6 answers omit the link | Returned text ends early or at the URL label. Generation budget or speech cleanup may contribute | LIVE, CHATLIVE | Preserve URL separately and validate required fields |
| C5 | FilesystemVerifier | 13 Verification | Extra suffix accepted once | Confirmed containment test in capabilities/filesystem/verification.py:163–197 | CONTROL 01 | Compare approved bytes or digest for exact-write tasks |
| C9 | Qwen plain | 3 Tool selection | 3 human requests for an editable input | Human action selected without a blocker | LOCAL | Constrain handoff to evidenced obstructions |
| C9 | nvidia/nemotron-3.5-lightning:free | 2 No usable action | 1 empty response | Reported length stop at 96 completion tokens | FREE 01 | Measure action availability at a larger budget separately |
| C9 | OpenRouter | 15 External service | 1 HTTP 429 | Rate limit, no model attribution | FREE 02 | Schedule a new block under available quota |
| C10 | Qwen plain | 2 Planning | 6 incomplete JSON strings | HTML appeared where code was expected | LOCAL, LOCALFIX | Supply structured label/value pairs and validate JSON |
| C10 | Qwen chat | 9 Permission | 3 exports blocked | Fixture targeted protected SAM_DATA_DIR. The policy worked | CHAT | Use a disposable sibling export directory |
| C10 | Qwen chat | 3 Argument and 13 verification | 3 overlong files accepted against proposed text | Writer received 36 bytes. Verifier lacked an independent label constraint | CHATFIX | Bind verification to the DOM value before generation |
| C12 | Both Qwen | 10 Reasoning | 6 incorrect Git summaries | Both confused revision with branch. Counts were inferred from raw text | LOCAL, CHAT | Supply labeled Git fields and compute counts directly |
| C13 | Qwen plain | 2 Planning | 3 unusable action lists | Unexpected action key prevented dispatch | LOCAL | Validate the schema before execution |
| C13 | Qwen chat | 3 Tool selection | 3 unnecessary handoffs | Detector recorded a dismissible overlay. No click proposed | CHAT | Include a grounded dismiss action and verify modal removal |

Evidence arms map to traces/Cnn_ARM_RUNnn.json through evidence_index.csv. See 08_FAILURE_ANALYSIS.md for interpretation.
