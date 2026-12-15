# SAM — Phase 1 analysis and preparation plan

## Project identity

Bangalore Institute of Technology, Bengaluru • Department of Artificial Intelligence & Machine Learning • B.E. in AI&ML • 2026–27

**SAM – A Modular Agentic Framework for OS-Level Task Automation**  
PID 17, V Semester, 2024 batch  
Akepati Spurthi — 1BI24AI004  
Kummitha Venkata Reddy — 1BI24AI030  
Dr. Kempanna M — Associate Professor and Head of Department

The cover slides in both presentations agree. The department will provide the cover and certificate. Reserve their two Roman-numbered positions and keep all attestations, signatures and dates for the department.

## Understanding and evidence

SAM is a Windows assistant for natural-language requests whose outcomes can be checked against an application or file. The engineering question is how a user can change or decline an action while a system is planning, scheduling or verifying it. A change of destination during a pending file overwrite provides a running example with two independently inspectable files.

The project decks establish objectives and proposed specifications. The linked methodology diagram describes the interaction loop. The local working tree on automation/browser, based on bbc919c with additional local changes, establishes what the prototype contains. The historical phase audits and browser acceptance material describe earlier runs with narrower objectives. They cannot determine experimental values for a new report protocol. The separate BRMK507 literature assignment has a different remit.

## Sequence and preparation

Start with cover and certificate positions, acknowledgement, abstract, contents, list of figures and list of tables. Follow the eight chapters with serial references and an evidence-based outcomes statement. Target 30–50 A4 pages including preliminary matter. Preserve all 54 sections in the supplied order.

| Chapter | Preparation and source material | Intended exhibit or decision |
| --- | --- | --- |
| 1. Introduction | Define the cost of an ambiguous outcome. Translate the four presentation objectives into questions about planning, intervention, authorisation and evidence. Bound the work to Windows. | Use one existing file and a revised destination to define success precisely. |
| 2. Literature Survey | Compare execution-based benchmarks, desktop agents, human–AI interaction, dependency planning, verification and runtime permissions. Review the six uploaded studies alongside proceedings and publisher records. | Distinguish query completeness from observed desktop state. Avoid ranking unlike tasks by percentage. |
| 3. Requirements / Specifications | Derive functional acceptance criteria, reliability constraints, local and external dependencies and platform needs from the decks, manifests and registries. | Trace requirements to tests. Separate proposed hardware from the eventual host. |
| 4. Design and Methodology | Trace the canonical path from input to verification. Explain DAG validation, the approval transition, correction, read-only reconciliation and persistence. | Draw the component view, task dependencies, decision flow and database relationships. Distinguish enforced keys from logical joins. |
| 5. Implementation | Inspect the Python agents, Tauri client, tool registration, file writer, domain verifier, events, memory and browser fixtures. | Illustrate a real test interface, define what the screenshot proves and explain the limits of content checking. |
| 6. Results and Analysis | Predefine preconditions, test data, independent checks, denominators, timing and exclusion rules. Separate normal completion from correct refusal. | Provide blank case records, metric cells, graph position and evidence fields. Exclude old regression totals. |
| 7. Future Scope | Prioritise stronger content checks, predictable plan replacement, voice evaluation, concurrency and portable adapters. | Tie proposals to falsifiable acceptance criteria. |
| 8. Conclusion | Relate each objective to implementation evidence and remaining empirical questions. | State the boundary of the contribution without claiming a measured benefit. |

## Inputs still outstanding

The B.E. designation is confirmed. Department pages may arrive later. The experimental build, host, models, trial set, raw observations and figures remain open by design. No external distinction has been established. The pasted layout specifications govern the working copy because the available image shows SAM’s methodology.

## Research and verification notes

The reference list assigns [1]–[2] to OSWorld evaluations, [3] to human–AI interaction, [4] to Windows automation, [5]–[7] to coordination and verification, [8]–[10] to safety and runtime permissions and [11]–[13] to platform and library semantics. VeriMAP is authored first by Tianyang Xu according to the ACL proceedings. The implementation uses PydanticAI and a SAM scheduler. LangGraph and Pinecone are proposal options. The source includes local ChromaDB retrieval. No claim about the active model or retrieval configuration can be inferred from installation requirements.

## Source map for review

- Intake and agents — interaction/input_pipeline.py, agents/main_agent.py, agents/planner_agent.py, agents/execution_agent.py, agents/verifier_agent.py, agents/_concurrency.py.
- Task ownership — orchestration/orchestrator.py, orchestration/planning/planner.py, orchestration/planning/graph_builder.py, orchestration/task_graph/validator.py, orchestration/scheduling/scheduler.py and orchestration/lifecycle/modification_coordinator.py.
- Authority and effects — bootstrap/capabilities.py, execution/harness.py, execution/tools/calling_layer.py, execution/tools/base.py, security/capability.py, security/approval_manager.py, capabilities/filesystem/tools.py, capabilities/filesystem/verification.py and capabilities/browser/verification.py.
- Storage and interface — persistence/migrations/v001_task_approval_schema.py, v002_contacts_schema.py, v003_memory_schema.py, persistence/task_state_store.py, memory/retrieval/vector_store.py, server/ws.py, frontend/package.json and src-tauri/.
- Evaluation context — docs/TESTING.md, docs/audits/phase9g/, tests/security/test_human_in_the_loop_approvals.py, tests/execution/test_orchestrator_verification_gate.py, scratch/run_phase16re2r3_t4_acceptance.py and accompanying browser fixture captures.

