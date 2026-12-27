# Replacement guide by report section

The report was not edited. These are section-level insertions. Literal placeholder strings were not assumed.

* **4.8** — Paste the three opening paragraphs of 02_DATABASE_AND_CHROMA_SCHEMA.md and select the relevant table rows.
* **5.2** — “The evaluation used the [SAM repository](https://github.com/Kummithavenkatareddy/ai-assistant) on automation/browser at base revision a3600c8823db7c15899103122aa43f5e174a58e4, with local working-tree changes. The test host ran Windows 11 Home build 26300, Python 3.14.3 and Node 24.14.0.” Use 01_ENVIRONMENT_AND_MODELS.md for dependency versions.
* **6.2** — “The study used disposable Chromium contexts, isolated SQLite and ChromaDB stores, controlled file operations and a mock WhatsApp interface. The local model was Qwen3-4B-Instruct-2507 running on CPU through OpenVINO.” Insert Table 6.1.
* **6.4** — Insert Table 6.2 and refer to 03_TEST_CASE_SPECIFICATIONS.md for F1–F8. Retain C9 under F3 and F6.
* **6.5** — “The same local model achieved 14.3% (3/21) with plain input and 28.6% (6/21) with chat formatting. One hosted response was insufficient for a model ranking.” Insert Table 6.3.
* **6.6** — “The median measured durations were 7.967 s for plain input and 7.150 s for chat formatting (21 trials each). The backend handled 3/3 corrections and 3/3 interrupted writes. Exact-file verification agreed with independent inspection in 2/3 contrasts.” Insert Tables 6.4 and 6.5.
* **6.7** — Insert 09_EXPERIMENTAL_OBSERVATIONS.md, Table 6.6 and the SVG figures. Caption the verification chart as action-level agreement against requested outcomes.

Leave unresolved any model-specific correction or recovery figures, production-wide verification and false-success claims, cloud ranking, Gemini/OpenAI performance, total API cost, local token use, real WhatsApp acceptance or delivery, independent Wikipedia discovery, native reconnection, broad desktop generalization and a clean-checkout reproducibility claim.
