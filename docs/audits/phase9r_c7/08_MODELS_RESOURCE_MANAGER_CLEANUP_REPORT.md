# `models/resource_manager` Parity & Safe Cleanup Proposal (`9R-C7`)

## 1. Git Tracking & Safety Constraint

At Phase `9R-C7` completion:
- `git ls-files -- providers/resource_manager/` = **`0`** (the canonical `providers/resource_manager/` package introduced in `9R-C1` is present on disk and not yet committed to Git).
- `git ls-files -- models/resource_manager/` = **`0`** (7 legacy mirror Python modules remain on disk at `models/resource_manager/` pending Git commit of `providers/resource_manager/` and `9R-C9` cleanup).
- Per repository safety governance (`agents-hardening`), `models/resource_manager/` was **NOT** deleted from disk during Phase `9R-C7` because `providers/resource_manager/` is still untracked in Git (protecting against accidental work loss prior to commit).

## 2. File-by-File SHA-256 Parity & Diff Classification

| Filename | `models/resource_manager` SHA-16 | `providers/resource_manager` SHA-16 | Status & Diff Cause |
|---|---|---|---|
| `requests.py` | `b34c948293e6b699` | `b34c948293e6b699` | **Identical byte-for-byte** |
| `results.py` | `aad3c48aae7d8d8e` | `aad3c48aae7d8d8e` | **Identical byte-for-byte** |
| `__init__.py` | `fef7304da8e002e3` | `9012e397a5d0cecd` | Expected package import path rewrite (`models.resource_manager` -> `providers.resource_manager`) |
| `interfaces.py` | `28df4c8c8154138f` | `308275101343c6bb` | Expected package import path rewrite |
| `manager.py` | `c2bdc4cb3de49219` | `2615cd38945b6dfd` | Expected package import path rewrite |
| `policies.py` | `9c58314b8b14a3f0` | `7ddcc4def4e85991` | Expected package import path rewrite |
| `providers.py` | `90d7f1c02215697a` | `887466377ee0b85e` | Expected package import path rewrite |

## 3. Clean-Clone Reproducibility & Selective Cleanup Proposal

- Updated `tests/providers/test_resource_manager_reproducibility_9rc1.py` (`clean_clone` copy list includes `"interaction"`), confirming `providers.resource_manager` and all consumers import cleanly in a subprocess clone **without `models/`**.
- AST rule `test_no_models_resource_manager_references_anywhere` confirms **0** production or test imports of `models.resource_manager`.
- **Safe Post-Commit Action (`9R-C9`):** Once `providers/resource_manager/` is committed (`git add providers/resource_manager/`), `git rm -r models/resource_manager/` can remove the 7 duplicate legacy files safely without touching model weight binaries under `models/`.
