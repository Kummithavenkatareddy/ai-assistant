# SAM · BIT evaluation handover

**Preliminary component and model-assisted evidence, 27 December 2026.** Base commit a3600c8823db7c15899103122aa43f5e174a58e4, branch automation/browser. The report was left untouched.

Start with 10_REPORT_TABLES.md and 12_REPORT_PLACEHOLDER_REPLACEMENTS.md. The 74 case records comprise 42 local inferences, one hosted inference, four infrastructure blocks and 27 control trials. There were also 12 baseline pytest passes and one separate Vitest pass. The three additional C2 pytest executions are already in the 74. Database probes are setup checks.

| Model | Tasks attempted | Successful | Partial | Failed | Unresolved | Task success rate |
| --- | --- | --- | --- | --- | --- | --- |
| Qwen plain | 21 | 3 | 6 | 12 | 0 | 14.3% (3/21) |
| Qwen chat | 21 | 6 | 9 | 6 | 0 | 28.6% (6/21) |
| nvidia/nemotron-3.5-lightning:free | 1 | 0 | 0 | 1 | 0 | 0.0% (0/1) |

All case IDs have evidence at a stated boundary. This is not a measurement of unattended end-to-end SAM. The strongest findings are the C5 false positive, the C9 prompt difference and the repeatable C4 and C6 backend results. The weakest comparisons are hosted inference, full desktop reconnection and real delivery. The checkout changed concurrently in config/settings.json. See 01_ENVIRONMENT_AND_MODELS.md.

The CSV files and redacted JSON support reanalysis. Rebuild the summaries from the extracted package with Python 3.11+ using traces/assemble.py. Rerun live collection only in a separate working copy with appropriate access. No credentials or personal memory records are required for reanalysis.
