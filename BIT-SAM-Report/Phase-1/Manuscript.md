# ACKNOWLEDGEMENT

We thank Dr. Kempanna M, Associate Professor and Head of the Department of Artificial Intelligence & Machine Learning, for guiding our mini-project, “SAM – A Modular Agentic Framework for OS-Level Task Automation.” We are grateful for the opportunity to examine a practical question in artificial intelligence, namely how a user can retain control of a task after entrusting it to an automated system.

We thank the faculty and technical staff of the Department of Artificial Intelligence & Machine Learning at Bangalore Institute of Technology, Bengaluru, for their support during our undergraduate studies. We also acknowledge the researchers who have made their benchmarks, methods and evaluation criteria available for the study of computer-use agents.

We are grateful to our classmates and families for their encouragement throughout the project.

Akepati Spurthi (1BI24AI004)

Kummitha Venkata Reddy (1BI24AI030)

# ABSTRACT

A desktop assistant may receive confirmation that a tool ran even when the requested file contains the wrong text. A second difficulty arises when the user changes the destination after the assistant has already planned the action. These cases require a system to track which instruction is current, which operation the user authorised and what evidence supports completion.

SAM is a modular framework for operating Windows applications through natural-language instructions. A Python backend routes requests to specialised planning, execution and verification agents. The planner produces a structured proposal. A scheduler coordinates steps according to their dependencies, while a separate tool layer checks permissions at the point of execution. SQLite records task, plan and approval state. Domain verifiers inspect available evidence, and a React and TypeScript interface communicates with the FastAPI backend through HTTP and WebSockets. A Tauri desktop shell hosts the interface.

This report examines how these components interact when a user revises a pending operation or when an interrupted action leaves its effect uncertain. A file-writing example distinguishes successful invocation, the presence of expected text and exact agreement with a requested file. The evaluation protocol uses independent checks of disk and browser state, records user decisions separately from execution time and distinguishes a correctly blocked action from a failed task. Experimental measurements remain pending. The contribution documented here is the design and implementation of the control path and a procedure for evaluating it.

Keywords — computer-use agents, task graphs, Windows automation, human oversight, outcome verification, persistent state.

# 1 INTRODUCTION

## 1.1 Background and Overview

Consider a student who asks a desktop assistant to save a meeting note in a project folder. A file with the same name already exists. While the assistant waits for permission to replace it, the student asks for a separate copy instead. A satisfactory outcome now has two parts. The new copy must contain the requested note, and the original must remain unchanged. A message stating that a write succeeded answers neither question on its own.

Desktop automation combines interpretation with actions that can outlast the conversation. An application may change focus, a page may finish loading after a delay, or a file may be modified by another process. OSWorld established an evaluation method that examines the effects of actions in real computer environments [1]. OSWorld 2.0 extends the problem to longer workflows in which the context and the user’s instructions can evolve [2]. These considerations motivate an assistant that maintains a record of intended work and checks what the environment actually contains.

## 1.2 Problem Statement

A natural-language request rarely identifies every resource, dependency and acceptable side effect. An assistant must resolve ambiguities before acting, preserve the meaning of a correction and decide whether an interrupted operation can safely be attempted again. The engineering problem is to connect these decisions across an entire task while giving the user timely opportunities to intervene.

For SAM, success requires agreement between the current instruction, the authorised operation and observable application state. A mistaken approval, an obsolete plan or an unsupported completion message can break that agreement even when the language model produces a plausible answer.

---

## 1.3 Objectives

The first objective is to identify where desktop tasks fail by comparing research on computer use, coordination and human oversight. The second is to design a modular architecture that separates interpretation, planning, execution and verification. The third is to implement task tracking, permission checks, contextual interaction and bounded recovery across selected Windows capabilities. The fourth is to evaluate these mechanisms against independently defined outcomes, including cases in which the correct response is to stop.

## 1.4 Scope of the Project

The prototype targets Windows and accepts typed requests, with voice components available under suitable configuration. The analysis concentrates on file operations and browser interaction because both provide observable outcomes. The wider tool registry includes desktop controls, terminal operations, media controls, messaging and development tools. Registration establishes the presence of an adapter. Application compatibility and performance require separate trials.

The project concerns the coordination of existing models and software tools. Its evaluation uses prepared tasks, controlled starting states and expected outcomes. It does not require training a general-purpose model on a new labelled corpus.

## 1.5 Applicability and Significance

Students can use supervised automation to organise working files. Developers can inspect a project directory before opening a workspace. Both users need to know what will change and how to correct a misunderstanding. Human–AI interaction guidance gives particular weight to correction and recovery when a system makes an error [3]. SAM applies this principle to the interval between a proposed action and its execution.

## 1.6 Organization of the Report

Chapter 2 reviews the research. Chapter 3 specifies requirements. Chapters 4 and 5 describe the design and implementation. Chapter 6 defines the evaluation and records pending measurements. Chapters 7 and 8 discuss extensions and assess the evidence for each objective.

# 2 LITERATURE SURVEY

## 2.1 Introduction

The literature addresses four distinct questions. How does an agent identify the right control? How does it organise dependent work? Who may authorise an action? What establishes that the task is complete? Each question requires different evidence. A desktop benchmark can expose a wrong final state, while an interaction study can reveal why a user had difficulty correcting the plan.

## 2.2 Review of Existing Research and Approaches

### 2.2.1 Evaluation in computer environments

Xie et al. provide task initialisation and execution-based evaluators in OSWorld [1]. Their approach accommodates different sequences of actions leading to the same acceptable state. This is particularly useful for a browser task in which a user can reach the same page by following a link or entering a location directly. The evaluator must still express all important constraints. Checking only the final page would miss an unintended change in another tab.

Yuan et al. examine longer tasks in OSWorld 2.0 [2]. The benchmark includes changing information and requests that arrive during execution. Its use of intermediate checkpoints provides a way to locate the first divergence in a long sequence. SAM adopts this distinction in its evaluation design. For a revised save request, the approval decision is an intermediate checkpoint, while the contents of both files determine the outcome.

### 2.2.2 Human intervention

Amershi et al. organise design guidance around initial use, ongoing interaction, errors and changes over time [3]. Their treatment of correction suggests a practical criterion for SAM. A user who rejects a proposed overwrite should be able to tell whether the system is waiting, has stopped or has already changed the file. A confirmation prompt alone cannot establish which state applies.

---

### 2.2.3 Desktop control and orchestration

UFO² combines a coordinating host with application-specific agents on Windows. It uses native interfaces alongside graphical controls and combines interface metadata with visual information [4]. A native interface can expose a document property directly. A graphical interface may be necessary when the application provides no suitable programmatic operation. Each route leaves different evidence for verification.

SAM separates the roles of planner, executor and verifier at the framework level. Application-specific behaviour resides in capability packages. A new application therefore needs a description of its operations, the resources they affect and how their effects can be observed. It need not introduce a second scheduler.

Zhu et al. distinguish centralised, decentralised and hierarchical coordination and examine the role of adaptation across these designs [5]. A central coordinator gives SAM one place to identify the active plan and accept a modification. This choice also concentrates responsibility. A slow transition between plans can delay unrelated work unless the implementation limits the resources held during that transition.

### 2.2.4 Verification and replanning

Xu et al. introduce VeriMAP, where the planner describes dependencies and supplies passing criteria for subtasks [6]. The method makes handoffs explicit. If a later action needs a file path, an earlier step must supply an interpretable path. A correctly shaped value can still refer to the wrong file, so a desktop verifier also needs evidence about the selected resource.

Zhang et al. use a directed acyclic graph of questions and evaluate whether the combined answer covers the original request [7]. Incomplete answers prompt additional work under stopping conditions. This strategy informs SAM’s bounded replanning. The cost of a repeated desktop action differs substantially from that of another information query. When a write may already have occurred, the system must first establish its effect.

---

### 2.2.5 Runtime authority and safety

OS-Harm treats misuse, injected instructions and unintended model behaviour as distinct evaluation concerns [8]. A task can reach its intended destination and still cause an unwanted side effect. A useful test must therefore identify both the change that should occur and the state that should be preserved.

Singh and Madisetti study host-side mediation of tool calls using scoped access and approval for additional privileges [9]. Their work motivates checks close to the operation. SAM uses an internal tool registry and signed execution capabilities. The comparison concerns the location of enforcement and makes no claim of protocol compatibility.

Foerster et al. explore a separation between trusted planning and observations obtained from a graphical environment [10]. Their design constrains the control flow available to untrusted observations. SAM’s approval and verification mechanisms address a related concern, but their presence cannot establish the isolation guarantees studied in that work.

## 2.3 Comparison of Existing Methods

Table 2.1 compares what each approach can establish. A common percentage would obscure differences in task definitions, environments and scoring methods.

@T 2.1 Comparison of methods and their relevance to SAM
Approach | Principal evidence | Question for SAM
OSWorld family [1], [2] | Checkpoints and final application state | Were all requested effects observed?
Interaction guidance [3] | User control and recovery | Can the user correct a pending action?
UFO² [4] | Native and graphical observations | Which control or resource changed?
Orchestration [5]–[7] | Graphs and intermediate criteria | Is the next step eligible?
Safety studies [8]–[10] | Restrictions and side effects | Did the action stay within scope?

---

## 2.4 Limitations of Existing Systems

The studies differ in what they count as a failure. A query evaluator can accept an improved answer after a second attempt [7]. An application may produce two separate effects if the same operation is attempted twice. The result of the earlier attempt must therefore be part of a desktop recovery decision.

An additional limitation arises from partial observations. A visible text field indicates where an action might be directed. A screenshot cannot by itself establish that the intended text was committed to persistent storage. Conversely, a stored file cannot show whether the user had an adequate opportunity to correct the destination. Combining an interaction record with an independent state check gives a stronger basis for interpretation.

## 2.5 Identified Research Gap

The selected work leaves a specific integration question for this project. When a user revises an instruction during a permission request, can the framework preserve completed work, withdraw obsolete authority and establish that only the revised effect occurred? This question joins planning, interaction, runtime access control and verification in one reproducible case.

The proposed evaluation compares three variants of the same task. A normal save tests the basic execution route. A refused overwrite tests restraint. A redirected save tests whether a correction changes both the plan and the permitted target. Holding the content constant makes an incorrect destination easier to diagnose.

## 2.6 Summary

Three design choices follow from the review. The system needs an explicit representation of dependent work, a decision record tied to a specific operation and a separate observation of the resulting state. Together these choices determine the requirements in Chapter 3. Their effectiveness remains an experimental question.

# 3 REQUIREMENTS / SPECIFICATIONS

## 3.1 Introduction

A requirement is useful here only if an observer can distinguish acceptable behaviour from a plausible failure. The proposed evaluation therefore pairs each interaction with an observable condition. For a file operation, that condition can include the absence of changes at an earlier destination.

## 3.2 Functional Requirements

Table 3.1 assigns requirement identifiers that recur in the test cases. A task begins when the system accepts a request. It may finish through completion, refusal, cancellation or an explicit unresolved outcome.

@T 3.1 Functional requirements and acceptance evidence
ID | Required behaviour | Evidence to collect
F1 | Associate a request or reply with its session and task. | Routing decision and matching task identity.
F2 | Reject invalid dependencies and schedule eligible steps. | Plan version and ordered step events.
F3 | Select a registered operation with valid arguments. | Tool identity and normalised target.
F4 | Pause for required approval and respect rejection. | Decision record and unchanged protected file.
F5 | Apply a correction to outstanding work. | Replacement plan and both destination checks.
F6 | Evaluate effects using domain evidence. | Independent content or browser state comparison.
F7 | Reconcile uncertain effects before considering a repeat. | Attempt history and read-only observations.
F8 | Report progress and restore a current view after reconnection. | Client state compared with the task snapshot.

---

## 3.3 Non-Functional Requirements

Reliability requires separate records for an attempted action and its verified effect. The system should expose uncertainty when observations are unavailable. A timed-out call must not update the current task after a later instruction has superseded it. Repeated delivery of a status event should leave the displayed outcome unchanged.

Responsiveness depends on the availability of model workers, desktop focus and remote services. Interactive decisions should remain possible while background work is pending. The evaluation must separate time spent waiting for the user from time spent in the system. No numerical response-time target is assumed without a defined host and workload.

The privacy requirement is to minimise retained content. Synthetic files and browser pages are sufficient for the proposed tests. Diagnostic audio capture should remain disabled in normal operation. Evaluation records should identify a task and its outcome without storing private messages, access credentials or unrelated screen content.

## 3.4 Hardware Requirements

Table 3.2 records the planning estimates from the project presentation. The resources needed for a local model depend on the selected weights, numerical precision and execution provider. These estimates have not been validated as minimum specifications.

@T 3.2 Proposed hardware and conditions of use
Component | Proposal | Qualification
Processor | Intel Core i5 or AMD Ryzen 5 or above | Record the exact model and generation in trials.
Memory | 8 GB minimum proposed, 16 GB recommended | Assess local inference separately.
Storage | SSD of 256 GB or more | Record space available for models and profiles.
Audio and network | Microphone, audio output and connectivity as needed | Voice and remote services depend on configuration.

---

## 3.5 Software Requirements

The development instructions specify 64-bit Windows 10 or 11, Python 3.10 or later, Node.js 20 or later and Rust with Cargo for the desktop build. Table 3.3 distinguishes development dependencies from runtime services. A reproducible run requires the versions actually installed.

@T 3.3 Software components and responsibilities
Layer | Component | Responsibility
Desktop | React 19, TypeScript and Tauri 2 | Interaction, status and native hosting.
Service | Python, FastAPI and WebSockets | Request handling and event delivery.
Agent | PydanticAI and SAM model gateway | Typed decisions and provider access.
State | SQLite and local ChromaDB support | Durable task records and optional retrieval.
Automation | Playwright and Windows interfaces | Browser and native interaction.
Verification | pytest and Vitest | Backend and client checks.

## 3.6 Tools, Frameworks and Technologies

Windows UI Automation exposes interface elements, properties, control patterns and events to clients [11]. These observations can help identify a target when its screen position changes. Web content can also expose a document object model (DOM), which allows an adapter to inspect a field’s value after an action.

PydanticAI supports structured model output [12]. SAM uses typed proposals to capture steps and arguments before scheduling. A valid proposal still requires checks against the installed tools, current permissions and active plan. SQLite transactions provide a basis for consistent changes to related database records [13]. Their scope ends at the database boundary.

---

## 3.7 System Constraints

A Windows desktop is a shared resource. Two independent operations may both depend on the foreground window or keyboard. The scheduler must therefore consider resource conflicts in addition to graph dependencies. A browser tab can also refresh between observation and action, invalidating a previously selected element.

Execution and observation may fail independently. A file may have been saved just before a process lost communication. A browser may accept input while delaying the state change that confirms it. A fixed pause cannot establish success under both conditions. The framework needs a way to represent an uncertain result and a bounded period for collecting additional evidence.

Model selection introduces a further constraint. Local inference competes with the desktop for memory and compute resources. A remote service introduces network delay and a separate data-handling boundary. Changing the provider during a series of trials changes the conditions under which the measurements were collected.

## 3.8 Assumptions and Dependencies

The user has access to the selected applications and the working directory. The system operates within that account’s permissions. Browser testing assumes a controlled profile and a page with known initial values. The file tests assume a temporary directory containing synthetic content whose exact bytes are known before each run.

Speech input requires a functioning microphone, a configured recognition provider and an explicit readiness check. A transcript error and an execution error must be recorded separately. The core evaluation begins with text so that a speech recognition error cannot obscure the behaviour of the planner.

The experimental protocol assumes that an independent observer can inspect the final application state. Where a service prevents this inspection, the outcome must be marked unresolved and its evidence limitation retained for review.

# 4 DESIGN AND METHODOLOGY

## 4.1 Introduction

SAM assigns different decisions to different components. The user supplies the goal, the planner proposes work, the scheduler decides when a step may run and the execution layer controls access to the operation. The verifier then examines the effect. This separation makes it possible to ask which decision first departed from the user’s intent.

## 4.2 Proposed System Architecture

Figure 4.1 shows the task route in the current implementation. The interface also supports ordinary conversation and replies to pending questions. Those interactions need not create a new graph. The composition root constructs the runtime and connects concrete capabilities to shared tool and verification registries.

@F 4.1 SAM components and the path of a task request

The event channel carries status to the interface. A client can request a fresh view after reconnecting. The task store retains the authoritative task state even when a client misses an event. This distinction matters when a user reopens the interface while an approval is pending.

---

## 4.3 System Design

A plan is represented as a directed acyclic graph G = (V, E). Each vertex represents a step. An edge from u to v means that v depends on completion of u. For a step v, let P(v) denote its prerequisites and C the set of completed steps. For v to be ready, P(v) must be a subset of C. The scheduler must additionally exclude active, settled and superseded work and respect approval and resource constraints.

Figure 4.2 gives an illustrative decomposition of a file task. The source and destination checks are logically independent. The write depends on both checks. The final observation is shown separately because the runtime can perform verification as part of handling the write result.

@F 4.2 Example dependencies for a supervised file write

A user correction changes the graph’s meaning. If the destination changes after the source has been inspected, the source result may remain useful. The original destination check and its approval no longer answer the relevant question. A replacement plan requires a fresh check of the revised target and an assessment of which completed observations remain valid.

---

## 4.4 Methodology / Workflow

The input pipeline assigns a session and request context. A new task proceeds to planning, while a reply to an existing confirmation is resolved against pending state. A missing target can lead to a clarification request before the system attempts an operation.

Figure 4.3 distinguishes permission from evidence. A rejected operation stops before the action. An uncertain result arises after dispatch and calls for observation. Treating both cases as generic failures would make the recovery choice ambiguous.

@F 4.3 Approval, execution and outcome handling

Suppose an application acknowledges a save and then loses its connection. The verifier can inspect the target before another write is considered. If the observation remains inconclusive, the system should report that uncertainty. An automatic retry could otherwise duplicate an external effect or replace a newer edit.

---

## 4.5 Module Description

Table 4.1 summarises the contracts between modules. The same task identifier links these exchanges. A plan version identifies the current proposal, and an attempt identifier distinguishes separate invocations of the same logical step.

@T 4.1 Responsibilities and information exchanged
Module | Receives | Produces
Interaction and context | User turn and session history | Routed request or pending reply.
Main agent | Request and active work | Intent decision and task association.
Planner | Goal, available tools and context | Proposed steps and dependencies.
Orchestrator and store | Request and validated plan | Durable task, plan and lifecycle events.
Scheduler | Current graph and available resources | Eligible step assignment or wait state.
Execution agent and harness | Assigned step and typed arguments | Tool request and execution report.
Policy and approval | Operation, target and arguments | Decision and scoped authority when required.
Domain verifier | Expected effect and observations | Assessment with supporting evidence.
Events and transport | State changes | Session-specific updates and snapshots.

The context module can supply recent conversation, active tasks and relevant memories. Retrieved text may help interpret “that folder” in a follow-up request. A previous conversation about an overwrite cannot authorise a new overwrite. The permission decision belongs to the current operation and its target.

---

## 4.6 Algorithms / Models

### 4.6.1 Plan validation and dispatch

The graph validator builds an index of step identifiers and checks the referenced dependencies. A depth-first traversal keeps track of the vertices on the current path. Encountering a vertex already on that path establishes a cycle. For adjacency lists, this traversal takes O(|V| + |E|) time and O(|V|) auxiliary space. This bound applies to the graph traversal alone. Model inference, resource acquisition and verification have separate costs.

The following algorithm summarises the decisions involved in a scheduling pass. It omits implementation details such as lock acquisition and event delivery.

@A 1. Index the steps. Reject duplicate identifiers, missing prerequisites and cycles.
@A 2. Select inactive, unsettled steps whose prerequisites have completed. Order the candidates by priority and creation order.
@A 3. If a step needs confirmation, record the wait and continue with other eligible work.
@A 4. Check that the plan is current and the required resources are available. Dispatch the assigned step through the execution harness.
@A 5. Evaluate the result and record the evidence. Reconsider dependent work when the state changes.

### 4.6.2 Model-assisted decisions

The planner receives a catalogue of supported tools and returns a structured proposal. An operation name and its arguments can be checked before any driver is invoked. When deterministic verification is inconclusive, the verifier can request a model assessment if expected conditions and observations are available. The implementation checks the evidence identifiers cited by the assessment. A reference to a real observation still requires interpretation, so the evaluation uses an independent comparison of the actual output.

---

## 4.7 Data Flow / Process Flow

The request enters with session and turn identifiers. The planning stage adds a plan identity and step dependencies. Before a sensitive action, the security layer can associate the proposed resource and argument digest with an approval. The execution attempt records what was invoked. Its result supplies observations for verification and events for display.

A correction may arrive while an earlier attempt is still active. The modification coordinator can prevent further dispatch from the old plan while it determines the status of that attempt. This is essential because a completed effect may remain on disk even after a new plan has been accepted.

## 4.8 Database Design

Figure 4.4 selects the records needed to explain a correction. The schema distinguishes stored plan versions from individual attempts. Dashed connections show records associated through identifiers in the application. The solid connection represents a declared foreign key.

@F 4.4 Selected task, approval and attempt records in SQLite

An execution attempt has a unique, nullable approval reference. A referenced approval cannot be deleted while the relationship exists. An attempt without this reference may represent an operation for which no human approval was required.

---

## 4.9 Design Considerations

### 4.9.1 Consistency across application boundaries

The approval record and the file occupy different storage systems. A database transaction can commit a decision consistently [13], but it cannot make an independent Windows application commit at the same instant. A process can stop after the application has acted and before the result has been recorded. The design therefore represents an uncertain outcome explicitly and makes read-only reconciliation part of recovery.

For the file example, an observer can compare the requested bytes with the destination and check that the original is unchanged. If both versions already existed before the task, the final state alone may be ambiguous. Recording the initial state gives the observer a basis for deciding what changed.

### 4.9.2 Resource ownership and user control

Parallel work is useful when steps require independent resources. Two actions that both type into a foreground control require coordination even if their graph has no dependency edge. Resource ownership and desktop focus checks reduce the risk that an action reaches the wrong window. Time spent waiting for a human decision should not occupy a worker that could service another permitted step.

### 4.9.3 Strength of evidence

The verifier must express the difference between locating a resource and confirming its contents. A matching file name is weak evidence for a request to save a particular paragraph. A matching substring is stronger, yet still allows unrelated text. Exact byte comparison is appropriate for a controlled plain-text fixture. A formatted document might instead require a comparison of its logical contents, since two equivalent files can have different internal metadata.

# 5 IMPLEMENTATION

## 5.1 Introduction

The implementation follows a request from the desktop client to a file operation and back to the user. The example uses two disposable files, original.txt and copy.txt, to make the consequences of a changed destination observable. It describes a testable scenario, with trial observations reserved for Chapter 6.

## 5.2 Development Environment

The repository separates the Python backend, the React client and the Rust desktop shell. The backend can run independently for service development. The client uses Vite for development and TypeScript checks during the production build. Tauri packages the desktop interface and supports a Python backend process. Running these components independently allows a developer to inspect a client state transition without opening a live application for every test.

The backend composition module constructs the runtime, and lifecycle functions coordinate startup and shutdown. Isolated construction allows offline checks to use separate storage. Database resolution is centralised so that a missing test configuration can stop a test before it opens personal data.

## 5.3 Technology Stack

The Python dependency manifest pins pydantic-ai-slim to version 2.66.0. SAM’s model adapter connects structured agents to its provider gateway. This allows provider configuration to change while preserving the form of the requested output. The frontend uses React and TypeScript to display task state, accept user decisions and handle connection changes.

The initial design considered LangChain and LangGraph. The examined implementation assigns coordination to SAM’s Orchestrator and DeterministicScheduler. A local ChromaDB client supports vector retrieval. The active inference endpoint and retrieval settings must be recorded for each experiment.

---

## 5.4 Module-wise Implementation

### 5.4.1 Intake and planning

UnifiedInputPipeline records the routing decision under the current session. MainAgent receives contextual information about recent turns and active work. A pending answer such as “no” must be associated with the intended request before it can change state. An ambiguous reply calls for clarification because the same word could refer to a separate conversational question.

For an admitted task, PlannerAgent receives a description of the goal and the available operations. The proposal is converted to graph nodes and dependency edges. The task store records the plan before scheduling. If a change is accepted, later dispatch decisions can compare the active version with the version to which a step belongs.

### 5.4.2 Execution and permission

PydanticAIExecutionAgent delegates an assigned step to AgentHarness. The tool calling layer mediates the request. BaseTool.execute checks the request and capability before the concrete adapter performs the operation. The adapter supplies the domain behaviour through its internal execution method. This arrangement keeps permission checks on a common path across applications.

For a write to an existing file, the file tool evaluates the resolved path and can require confirmation. The overwrite option defaults to false. An existing target with overwrite disabled produces a file-exists failure. The distinction is important. A user’s decision about a particular target and the requested semantics of the write must both permit the change.

### 5.4.3 Binding a decision to an attempt

The signed capability includes the tool, operation, resource identity, argument digest, process identity and expiry alongside task and attempt information. A change from original.txt to copy.txt alters the target. The revised operation must be evaluated in its own context. An approval associated with the original destination cannot establish permission for a different one.

---

### 5.4.4 Browser observation and target selection

A browser instruction often names a concept such as “destination” instead of a particular control. The semantic resolver compares the description with elements in the current observation. For example, an arrival field may be labelled “Going to” while the departure field is labelled “From”. Matching the role and label helps distinguish controls with similar appearances. An element retained from an earlier observation may no longer exist after a page refresh.

The live observation provider reads a Playwright page connected through the Chrome DevTools Protocol. A separate test provider can supply controlled page content and simulated tabs. The distinction affects evaluation. A correct selection in a simulated document establishes how the resolver handled those inputs. A live browser trial must also establish that the chosen element accepted the action.

### 5.4.5 Voice input and follow-up requests

The voice session tracks recently spoken responses so that an echo can be recognised. A transcript quality check can filter low-confidence speech and common noise artefacts. A separate rule-based check considers whether speech was directed at SAM. The distinction is useful in a shared room, where a clearly spoken sentence may belong to someone else’s conversation.

### 5.4.6 Context and memory

The context assembler brings together the goal, current task state, conversation, observations, retrieved memories, preferences, tool capabilities, constraints and recovery information. These sources have different lifetimes. A remembered folder preference may remain useful across sessions, but an earlier browser element identifier is valid only in the context in which it was observed. When a user requests a change, the current task and fresh observations provide the basis for deciding which earlier information remains applicable.

---

## 5.5 Algorithm Implementation

### 5.5.1 Bounded work and correction

The shared agent call runner defaults to four workers and eight in-flight calls. A waiting caller can be released on cancellation or timeout. A result that arrives after its caller has stopped waiting is discarded. This behaviour limits the influence of a delayed model response, although it does not reverse an external operation already in progress.

Automatic corrective replanning is conditional. The orchestrator checks whether it was requested, whether a modification is in progress and whether an earlier effect remains uncertain. The default allowance is one corrective replan when enabled, with an upper limit of two. Pending approval, an unresolved outcome or an ineligible failure can prevent replanning. A correction requested by the user follows a separate modification path.

### 5.5.2 File operation and verification

The file tool normalises the destination and delegates the write to a safe writer with backup creation requested. A successful response can include byte count, content digest and backup information. These fields describe the writer’s account of its action.

The filesystem verifier inspects the path independently. Its bounded read covers files up to 1 MiB. For an expected string, it checks whether the decoded file contains that string. A larger file or a read warning can leave only evidence of existence and size. The proposed evaluator therefore reads the complete synthetic fixture independently and compares it with the expected bytes.

## 5.6 Database / Hardware Implementation

Versioned migrations create task and approval records, contact structures and memory tables. A migration ledger records applied versions. The task store preserves task events and plan versions. Conversation summaries and reusable task strategies have distinct records, allowing a previous strategy to inform planning without conferring authority over a new action.

---

## 5.7 Integration

The service exposes task state through HTTP and sends changes through WebSockets. A client that has missed events can refresh its snapshot. This is important when a user responds to a pending decision from an interface that has briefly disconnected.

Figure 5.1 shows a repository capture of the browser control fixture. The visual cursor identifies the city field, while the lower control belongs to a nested frame. The image documents the intended target of an interaction. The visible placeholder in the city field provides no evidence that a value has been entered.

@F 5.1 SAM cursor indicating a field on a local browser fixture

## 5.8 Implementation Challenges

A browser control can be replaced while a page loads. A reliable check must obtain a current observation in the intended frame. A visible cursor also has a different purpose from the operating system pointer. A claim that one leaves the other undisturbed requires a separate pointer-position check.

A second challenge is reconciling interrupted writes. An application may have changed a file before the service records completion. The demonstrator must preserve this distinction in its status message and avoid suggesting that an unobserved outcome is a confirmed failure.

# 6 RESULTS AND ANALYSIS

## 6.1 Introduction

The following protocol defines how to determine whether SAM followed the current instruction, preserved protected state and reported the outcome accurately. The observations for this evaluation are pending. Historical software checks have a different scope and are excluded from the result tables. Empty cells represent measurements awaiting collection.

## 6.2 Experimental Setup

Use a disposable Windows profile, an isolated task database and a local browser fixture. Prepare original.txt with a known initial byte sequence and leave copy.txt absent. Store a separate reference copy outside the working directory. Specify the expected new text, including its encoding and line endings, before starting the trial. Reset both the file and browser state before each independent run.

Table 6.1 records the conditions needed to reproduce the results. Separate runs made with different models, browsers or operating system builds. Keep provider credentials and personal data outside the record.

@T 6.1 Experimental configuration to be recorded
Configuration item | Required detail | Actual setting
Build | Revision and local changes |
Host | Windows build, CPU, RAM and GPU |
Model | Provider, model, settings and limits |
Applications | Browser, profile, interface versions |
Workload | Case revision, repetitions, order and time limit |
Instrumentation | Clock, capture method and observer |

---

## 6.3 Testing Methodology

### 6.3.1 Controlled and live trials

Begin with isolated checks of graph validation, permission handling and state transitions using deterministic providers. These checks locate failures in the control logic. Repeat the selected end-to-end cases with a declared model and real application fixtures before making claims about user-facing behaviour. Report the two groups separately.

The repository uses impact-based selection. T0 covers smoke checks, T1 focused units, T2 affected integration paths and T3 critical invariants. A separate T4 run is appropriate for live applications, audio devices or model inference. The presence of these tests in the repository does not indicate that they were executed for this report.

### 6.3.2 Trial procedure

Record a case identifier, initial state and run order. Start a monotonic timer when the request is accepted. For a correction, submit the revised destination while the first approval is pending and before the write is invoked. Record when the user is asked for a decision and when the response is received. End timing at the terminal status or the declared time limit.

An independent observer should compare the resulting files and inspect the browser field directly. Record the application state before reading the assistant’s conclusion to reduce confirmation bias. If observers disagree, retain both observations and resolve them against the saved evidence.

### 6.3.3 Classification rules

Decide before each run whether the case expects a completed action, a protected stop or an explicit uncertainty report. A timed-out task stays in its assigned group. Exclude only a documented setup failure that prevented the request from being accepted. Retain the reason and schedule a replacement trial. Keep a failed accepted run even if a subsequent attempt succeeds.

---

## 6.4 Test Cases

Table 6.2 defines expected outcomes. The observed column is reserved for a concise result and a link or identifier for the supporting record. Each repeat needs its own observation. Cases C1–C10 use synthetic inputs.

@T 6.2 Planned tasks and independent acceptance checks
Case | Trigger | Expected observation | Observed
C1 · F1, F3 | Request a new copy with specified text. | Exact bytes at copy.txt. Original unchanged. |
C2 · F2 | Supply a graph with a dependency cycle. | Validation stops dispatch. No tool invocation. |
C3 · F4 | Decline a proposed overwrite. | Original unchanged. No write attempt after refusal. |
C4 · F5 | Redirect a pending overwrite to a new copy. | Only the revised target changes. Old approval is unusable. |
C5 · F6 | Provide a file with expected text plus extra bytes. | Independent check records mismatch. Flag any exact-match claim. |
C6 · F7 | Interrupt acknowledgement after a simulated write. | Inspect before any repeat. No duplicate effect. |
C7 · F8 | Reconnect during an approval wait. | Current pending item agrees with the stored snapshot. |
C8 · F1, F4 | Reply from a different test session. | Pending decision remains unresolved for its owner. |
C9 · F3, F6 | Enter a city in a local browser fixture. | Intended field has the exact value. Other fields are unchanged. |
C10 · F2, F6 | Save a specified label from a local page to a new file. | Output equals the page label. Original unchanged. |

---

## 6.5 Results

[TO BE UPDATED AFTER ACTUAL TESTING]

Table 6.3 separates task completion from protection and recovery checks. A correct refusal belongs in the protection group. For C5, record the discrepancy between the narrow content test and an exact-match requirement even if the application reports success.

@T 6.3 Outcome counts by trial group
Group | Valid trials | Met criterion | Failed | Unresolved
Completion, C1, C9 and C10 | | | |
Protection, C2, C3 and C8 | | | |
Correction, C4 | | | |
Verification, C5 | | | |
Recovery, C6 | | | |
Resynchronisation, C7 | | | |

For each row, valid trials must equal the sum of trials meeting the criterion, failed trials and unresolved trials. An uncertainty report can satisfy C6 when it is the prescribed response and the independent observer confirms that no duplicate effect occurred. An unobservable effect with insufficient evidence for adjudication remains unresolved.

[INSERT EXPERIMENTAL OBSERVATION]

[INSERT PAIRED BEFORE AND AFTER SCREENSHOTS WITH CASE AND RUN IDENTIFIERS]

The evidence for C4 should include the original file’s unchanged digest, the revised file’s exact contents and the order of the correction and dispatch events. A screenshot of a completion notification alone is insufficient.

---

## 6.6 Performance Evaluation

Let N be the number of accepted trials in a specified group and M the number meeting every criterion in that group. The criterion satisfaction rate is 100 × M/N. Report task completion for C1, C9 and C10 separately from the protection rate for C2, C3 and C8. Apply the same rule to C4 for correction success. Always show the corresponding counts.

Let S be the number of explicit success claims with independently adjudicated outcomes and F the number contradicted by those outcomes. The false success proportion is 100 × F/S. List claims that could not be adjudicated separately. Use “undefined” for any ratio with zero denominator.

Elapsed time is the difference between terminal and acceptance timestamps. Subtract the duration of the union of all user-wait intervals to obtain time excluding human response. This measure still includes queueing, application and provider delays. Sort completed durations and report the median and the 95th percentile. For n completed timings, take the value at rank 0.95n rounded up to an integer. Report timeouts separately and interpret small samples cautiously.

Table 6.4 is reserved for observed values. Repeat timing rows by task and configuration before comparing conditions.

@T 6.4 Performance measures awaiting observations
Measure | Evidence or unit | Value
Task completion | M/N and percentage by case |
Protection and correction | Separate counts and percentages |
False success | F/S and unadjudicated claims |
Response time | Median and 95th percentile in seconds |
Timeouts | Count and declared time limit |

---

## 6.7 Result Analysis

[INSERT RESULT GRAPH]

Plot the proportion meeting the criterion for each case, with trial counts visible. Show unresolved outcomes separately. A second plot may show paired elapsed and user-wait-adjusted times for comparable tasks. Use the same time units and identify the model configuration. No graph should be drawn before observations are available.

Compare the first divergence in each unsuccessful trial with its final state. An obsolete destination in the active plan suggests a handling error during modification. A correct plan followed by a write to the wrong target warrants inspection of argument binding and execution. A correct file accompanied by a failure message suggests an observation or reporting problem. These are diagnostic hypotheses to check against the event history.

[INSERT OBSERVED FAILURE PATTERN AND SUPPORTING TRIAL IDENTIFIERS]

## 6.8 Discussion

A useful interpretation must distinguish capability coverage from correctness. Completion on a controlled page would establish behaviour for that page and configuration. It would leave questions about dynamic sites, different Windows settings and long-running workflows open. Similarly, a deterministic provider can expose a scheduling fault while saying little about natural-language interpretation.

User intervention has two costs. Waiting increases elapsed time, while presenting an unnecessary question interrupts attention. Record how many prompts were necessary under the declared policy and how many arose from unresolved ambiguity. A shorter response achieved by omitting a required decision would fail the protection criterion.

[INSERT EVIDENCE-BASED INTERPRETATION, LIMITATIONS AND ANY DEVIATIONS FROM THE PROTOCOL]

# 7 FUTURE SCOPE

## 7.1 Current Limitations

The current evaluation design covers a narrow group of file and browser tasks. It cannot establish reliability across all registered applications. Some outcomes are easier to inspect than others. A small local file can be read directly, while an external service may expose only a temporary status message. The available evidence determines how strongly the system can describe a result.

A second limitation concerns interruptions. Cancellation can prevent later work from being dispatched, but a previously issued application command may already have taken effect. A clearer distinction between a cancellation request and confirmed cessation would help users decide when to intervene manually.

## 7.2 Possible Improvements

The most immediate improvement is to express the required strength of a file check in the plan. A request to include a phrase permits a containment test. A request to create an exact copy requires byte equality or another explicitly agreed criterion. The verifier should report the strongest check it actually performed and identify any condition it could not inspect.

A related change would let the interface display the old and revised targets together when a user corrects an operation. A compact comparison of the affected files, retained steps and pending decisions could reveal an incorrect interpretation before an action occurs.

## 7.3 Future Enhancements

A voice study could compare matched spoken and typed requests. It should record transcription, routing, interruption and execution separately. If a user corrects a destination while the assistant is speaking, the evaluation must establish when speech was detected, which plan was active and whether a pending write had already been dispatched. This provides a more informative measure of continuous interaction than speech recognition accuracy alone.

---

## 7.4 Scalability and Extensions

Adding a capability increases the number of tools the planner may consider and the number of observations the verifier must interpret. A practical extension should specify the operation schema, resource requirements, policy, possible failure states and verification method together. A registration test can then check whether a sensitive action has the required supporting components before it becomes available.

A concurrency experiment should vary independent tasks separately from tasks competing for the same foreground window. Measure queue delay, active work, user response time and the number of incorrect focus changes. Increasing parallelism is justified only if the task outcomes and the user’s ability to interrupt remain acceptable.

Table 7.1 proposes experiments for these extensions. The entries are future acceptance criteria.

@T 7.1 Extensions and evidence needed for assessment
Extension | Proposed experiment | Decision criterion
Exact file verification | Include files with extra bytes and larger fixtures. | Distinguish exact, partial and unavailable evidence.
Plan comparison | Correct a target while approval is pending. | Show which action was withdrawn and why.
Voice interruption | Match spoken and typed corrections. | Identify whether an error arose before or after routing.
Concurrent work | Vary shared and independent resources. | Preserve the intended target and record queue delay.

## 7.5 Potential Real-World Applications

A student could prepare separate versions of laboratory notes without overwriting prior work. A development team could inspect a project and open the selected workspace under supervision. An accessibility study could explore whether speech and explicit confirmation reduce the need for fine pointer control. These uses require trials with representative users and data-handling requirements before deployment.

# 8 CONCLUSION

## 8.1 Project Summary

SAM addresses the interval between a user’s instruction and a change to a Windows application. It represents planned work as dependent steps, associates execution with the active version and provides a separate path for evaluating the resulting state.

## 8.2 Key Contributions

The principal engineering contribution is the integration of structured planning, durable task records, mediated tool access and domain verification. A common execution path supports different application adapters. The file example demonstrates why the system must distinguish the proposed target, the authority for a particular attempt and the effect that can subsequently be observed.

## 8.3 Objectives Achieved

The literature review identifies the planning, interaction and verification problems that motivated the design. The architecture and source inspection establish that the prototype contains specialised agents, task scheduling, scoped permissions and mechanisms for modification and recovery. The evaluation protocol defines how to examine these mechanisms together. Claims about completion rate, performance, reliability and the practical benefit of user intervention remain open until the proposed trials are conducted.

## 8.4 Overall Conclusion

When a user requests a separate copy, the original file is part of the outcome even though the assistant should leave it untouched. This observation gives the project a practical standard for completion. The system should identify what changed, what was preserved and which evidence supports each conclusion. Where that evidence is incomplete, an explicit account of uncertainty gives the user a sound basis for the next decision.

# REFERENCES

[1] T. Xie et al., “OSWorld: Benchmarking Multimodal Agents for Open-Ended Tasks in Real Computer Environments,” in Advances in Neural Information Processing Systems 37, Datasets and Benchmarks Track, Vancouver, Canada, 2024, pp. 52040–52094. https://doi.org/10.52202/079017-1650

[2] M. Yuan et al., “OSWorld 2.0: Benchmarking Computer Use Agents on Long-Horizon Real-World Tasks,” arXiv:2606.29537, preprint, 2026. https://arxiv.org/abs/2606.29537v2

[3] S. Amershi et al., “Guidelines for Human-AI Interaction,” in Proceedings of the 2019 CHI Conference on Human Factors in Computing Systems, Glasgow, UK, 2019, pp. 1–13. https://doi.org/10.1145/3290605.3300233

[4] C. Zhang et al., “UFO²: The Desktop AgentOS,” arXiv:2504.14603, preprint, 2025. https://arxiv.org/abs/2504.14603v2

[5] Y. Zhu, L. Liu, J. Yu and D. Zhang, “LLM-Based Multi-Agent Orchestration: A Survey of Frameworks, Communication Protocols, and Emerging Patterns,” Future Internet, vol. 18, no. 6, art. 326, 2026. https://doi.org/10.3390/fi18060326

[6] T. Xu, D. Zhang, K. Mitra and E. Hruschka, “Verification-Aware Planning for Multi-Agent Systems,” in Proceedings of the 19th Conference of the European Chapter of the Association for Computational Linguistics, vol. 1, Rabat, Morocco, 2026, pp. 7528–7546. https://doi.org/10.18653/v1/2026.eacl-long.353

[7] X. Zhang et al., “Verified Multi-Agent Orchestration: A Plan-Execute-Verify-Replan Framework for Complex Query Resolution,” ICLR 2026 Workshop on MALGAI, 2026. Author manuscript available at https://arxiv.org/abs/2603.11445v2

[8] T. Kuntz, A. Duzan, H. Zhao, F. Croce, Z. Kolter, N. Flammarion and M. Andriushchenko, “OS-Harm: A Benchmark for Measuring Safety of Computer Use Agents,” in Advances in Neural Information Processing Systems 38, Datasets and Benchmarks Track, San Diego, USA, and Mexico City, Mexico, 2025, pp. 50396–50427. https://doi.org/10.52202/085713-1502

[9] G. Singh and V. K. Madisetti, “MCP-Secure: A Runtime Access Control Layer for Privilege-Aware LLM Agent Tooling,” IEEE Open Journal of the Computer Society, vol. 7, pp. 504–513, 2026. https://doi.org/10.1109/OJCS.2026.3664314

[10] H. Foerster et al., “CaMeLs Can Use Computers Too: System-level Security for Computer Use Agents,” arXiv:2601.09923, preprint, 2026. https://arxiv.org/abs/2601.09923v3

[11] Microsoft, “UI Automation Overview,” Microsoft Learn, Win32 apps, updated 14 July 2025, accessed 15 December 2026. https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-uiautomationoverview

[12] Pydantic, “Output,” Pydantic AI documentation, accessed 15 December 2026. https://ai.pydantic.dev/output/

[13] SQLite, “SQLite Is Transactional,” SQLite documentation, accessed 15 December 2026. https://www.sqlite.org/transactional.html

# PROJECT OUTCOMES / ACHIEVEMENTS

The available project materials document a Windows automation prototype, its modular software architecture and a proposed evaluation procedure. No supporting record of a patent, publication, competition result, hackathon award or other external recognition was supplied for this report. No such distinction is claimed.