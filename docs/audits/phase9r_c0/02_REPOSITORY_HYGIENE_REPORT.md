# Phase 9R-C0 — Repository Hygiene Report (`02_REPOSITORY_HYGIENE_REPORT.md`)

**Date:** 2026-11-25  
**Base Revision:** `agents-hardening` @ `33e50d47c2adc95a9a0c6349118d19cc6cd5125f`

---

## 1. Verified Git Tracking & Ignore Status

| Asset Category | `git ls-files` Count | `.gitignore` Coverage | Preservation & Action Status |
|---|---:|---|---|
| Virtual environment (`agent/`) | **`0`** | `.gitignore:11` (`agent/`) | Untracked & ignored (`7,163.90 MB` on disk) |
| Runtime databases (`database/`) | **`0`** | `.gitignore:41-46` (`database/*.db`, `*.db-wal`, `*.db-shm`, `*.db-journal`, `*.sqlite`) | Untracked & ignored (`memory.db`, `contacts.db` preserved untouched on disk) |
| Chrome profile (`scratch/chrome_profile/`) | **`507`** | **Added** `.gitignore:80` (`scratch/chrome_profile/`) | Local browser profile preserved untouched; Git untracking **PENDING explicit authorization** |
| Root debug WAVs (`debug_p019_*.wav`, `debug_p020_*.wav`) | **`0`** | `.gitignore:51` (`*.wav`) | Local WAV files left untouched; runtime writer now disabled unless `SAM_DEBUG_AUDIO_DUMP=1` |
| Wakeword testing/training fixtures (`tools/wakeword_testing/recordings/`) | `.gitkeep` tracked (`0` *.wav tracked; ignored locally via `tools/wakeword_testing/.gitignore`) | Existing `.gitignore` rules preserved | Preserved intact |
| Audit scratch artifacts (`docs/audits/**/scratch*`) | `26` staged under `docs/audits/phase9r_a/` (pre-existing) | **Added** `.gitignore:81-82` (`docs/audits/**/scratch/`, `docs/audits/**/scratch_*`) | Pre-existing staged files untouched; future ephemeral scratch ignored |

---

## 2. Chrome Profile Untracking Status (Pending Authorization)

- Because `git rm -r --cached -- scratch/chrome_profile/` modifies the Git index and explicit index-modification authorization was not supplied in Phase `9R-C0`, the command was **NOT executed**.
- All **507** tracked files under `scratch/chrome_profile/` remain in the current index and untouched on disk (file contents were never inspected or printed).
- **Exact pending operator command:**
  ```powershell
  git rm -r --cached -- scratch/chrome_profile/
  ```
- **Historical Exposure Note:** Untracking `scratch/chrome_profile/` removes it from future commits only; historical Git commits prior to untracking retain those objects until an explicit history rewrite (`git filter-repo` / BFG) is authorized by the repository owner.

---

## 3. Preserved Hidden First-Party Source (`models/resource_manager/`)

`.gitignore:32` (`models/`) currently ignores 7 first-party Python modules under `models/resource_manager/` (total **`1,385` physical LOC**) alongside 2 HuggingFace model cache files under `models/cache/laya/laya-browser/` and 1 wrapper `models/__init__.py`:

| Relative Path | Physical LOC | SHA-256 (first 16 hex) | Active Importers Found | Relocation Target |
|---|---:|---|---|---|
| `models/resource_manager/__init__.py` | 51 | `fef7304da8e002e3` | Internal package exports | `providers/resource_manager/__init__.py` (`9R-C7`) |
| `models/resource_manager/interfaces.py` | 98 | `28df4c8c8154138f` | `providers/llm/pydantic_ai_adapter.py:32`, `core/planner/planner.py:22`, `core/coordinator/*`, `core/integration/*` | `providers/resource_manager/interfaces.py` (`9R-C7`) |
| `models/resource_manager/manager.py` | 544 | `c2bdc4cb3de49219` | `core/integration/runtime.py:54` | `providers/resource_manager/manager.py` (`9R-C7`) |
| `models/resource_manager/policies.py` | 69 | `9c58314b8b14a3f0` | `core/integration/runtime.py:55`, `manager.py:26` | `providers/resource_manager/policies.py` (`9R-C7`) |
| `models/resource_manager/providers.py` | 295 | `90d7f1c02215697a` | `core/integration/runtime.py:57`, `manager.py:31` | `providers/resource_manager/providers.py` (`9R-C7`) |
| `models/resource_manager/requests.py` | 139 | `b34c948293e6b699` | `providers/llm/pydantic_ai_adapter.py:31`, `core/planner/planner.py:23`, `core/coordinator/*` | `providers/resource_manager/requests.py` (`9R-C7`) |
| `models/resource_manager/results.py` | 189 | `aad3c48aae7d8d8e` | `interfaces.py`, `manager.py`, `providers.py` | `providers/resource_manager/results.py` (`9R-C7`) |

- Exact copies + `MANIFEST.json` were preserved privately in a local checkpoint outside generated model caches and outside the Git repository (`docs` / source originals untouched in `models/resource_manager/`).
- No third-party model weights or cache files were copied into tracked directories.
