# Memory Subsystem & Database Specification

This document details the database schema and memory retrieval structures of the Buddy AI Assistant. It maps the SQLite tables, episodic memory boundaries, and the semantic vector search calculations.

---

## 1. Database Schema Specification

All persistent data for Buddy is managed inside the SQLite database: [database/memory.db](file:///c:/Users/kvred.SUHAS_NAIK_B/projects/ai-assistant/database/memory.db). The journal mode is configured to **WAL (Write-Ahead Logging)** to handle concurrent database transactions safely across multiple background threads.

```mermaid
erDiagram
    contacts {
        INTEGER id PK
        TEXT name
        TEXT relation
        TEXT notes
        TEXT created_at
        TEXT updated_at
    }
    preferences {
        INTEGER id PK
        TEXT key UK
        TEXT value
        TEXT updated_at
    }
    shortcuts {
        INTEGER id PK
        TEXT name UK
        TEXT target
        TEXT description
        TEXT created_at
        TEXT updated_at
    }
    history {
        INTEGER id PK
        TEXT command
        TEXT action
        TEXT params
        TEXT result
        TEXT timestamp
    }
    projects {
        INTEGER id PK
        TEXT name UK
        TEXT objective
        TEXT status
        TEXT created_at
        TEXT updated_at
    }
    project_tasks {
        INTEGER id PK
        INTEGER project_id FK
        TEXT task_text
        TEXT status
        TEXT created_at
        TEXT updated_at
    }
    session_summaries {
        INTEGER id PK
        TEXT summary_text
        TEXT achievements
        TEXT next_suggested_task
        TEXT timestamp
    }
    working_memories {
        INTEGER id PK
        TEXT project_name
        TEXT content
        REAL importance
        INTEGER frequency
        INTEGER is_pinned
        TEXT created_at
        TEXT updated_at
    }
    vision_history {
        INTEGER id PK
        TEXT timestamp
        TEXT question
        TEXT active_app
        TEXT analysis
        TEXT provider
        TEXT metrics
    }
    episodic_memories {
        INTEGER id PK
        TEXT timestamp
        TEXT summary
        TEXT people
        TEXT applications
        TEXT project
        TEXT websites
        TEXT topic
        REAL duration
        INTEGER importance
        TEXT emotion
        TEXT follow_up
        TEXT embedding
    }
    daily_summaries {
        INTEGER id PK
        TEXT date UK
        TEXT summary_text
        TEXT timestamp
    }

    projects ||--o{ project_tasks : contains
```

### Table Definitions

#### 1. `contacts`
* **Purpose**: Facts and relations Buddy knows about people.
* **Fields**: `id` (INT PK), `name` (TEXT, Index), `relation` (TEXT), `notes` (TEXT), `created_at` (TEXT), `updated_at` (TEXT).

#### 2. `preferences`
* **Purpose**: General settings, conversation configurations, active window states.
* **Fields**: `id` (INT PK), `key` (TEXT UNIQUE), `value` (TEXT), `updated_at` (TEXT).

#### 3. `shortcuts`
* **Purpose**: Named directory paths, URLs, or custom developer commands.
* **Fields**: `id` (INT PK), `name` (TEXT UNIQUE, Index), `target` (TEXT), `description` (TEXT), `created_at` (TEXT), `updated_at` (TEXT).

#### 4. `history`
* **Purpose**: Chronological log of processed commands and actions.
* **Fields**: `id` (INT PK), `command` (TEXT), `action` (TEXT), `params` (TEXT), `result` (TEXT), `timestamp` (TEXT, Index).

#### 5. `projects`
* **Purpose**: Track user development workspaces.
* **Fields**: `id` (INT PK), `name` (TEXT UNIQUE), `objective` (TEXT), `status` (TEXT), `created_at` (TEXT), `updated_at` (TEXT).

#### 6. `project_tasks`
* **Purpose**: Task items associated with specific projects.
* **Fields**: `id` (INT PK), `project_id` (INT FK), `task_text` (TEXT), `status` (TEXT), `created_at` (TEXT), `updated_at` (TEXT).

#### 7. `session_summaries`
* **Purpose**: High-level summaries compiled on application exit.
* **Fields**: `id` (INT PK), `summary_text` (TEXT), `achievements` (TEXT), `next_suggested_task` (TEXT), `timestamp` (TEXT).

#### 8. `working_memories`
* **Purpose**: Keywords-ranked context blocks injected into LLM calls.
* **Fields**: `id` (INT PK), `project_name` (TEXT, Index), `content` (TEXT), `importance` (REAL), `frequency` (INT), `is_pinned` (INT), `created_at` (TEXT), `updated_at` (TEXT).

#### 9. `vision_history`
* **Purpose**: Persistent log of screenshots and vision descriptions.
* **Fields**: `id` (INT PK), `timestamp` (TEXT, Index), `question` (TEXT), `active_app` (TEXT), `analysis` (TEXT JSON), `provider` (TEXT), `metrics` (TEXT JSON).

#### 10. `episodic_memories`
* **Purpose**: Log of high-level event episodes, complete with float arrays embeddings.
* **Fields**: `id` (INT PK), `timestamp` (TEXT, Index), `summary` (TEXT), `people` (TEXT JSON), `applications` (TEXT JSON), `project` (TEXT), `websites` (TEXT JSON), `topic` (TEXT), `duration` (REAL), `importance` (INT), `emotion` (TEXT), `follow_up` (TEXT), `embedding` (TEXT JSON float array).

#### 11. `daily_summaries`
* **Purpose**: Day-by-day markdown bullet digests.
* **Fields**: `id` (INT PK), `date` (TEXT UNIQUE), `summary_text` (TEXT), `timestamp` (TEXT).

---

## 2. Memory Life Cycle

```mermaid
sequenceDiagram
    autonumber
    participant DCM as DesktopContextManager
    participant EM as EpisodicMemoryManager
    participant LLM as AI Gateway / LLM
    participant DB as SQLite (memory.db)

    DCM->>EM: handle_context_changed(app, file, url)
    Note over EM: Active EpisodeState buffers context change
    
    alt Transition Trigger Met (e.g. coding ends / app changes)
        EM->>EM: Concludes active EpisodeState
        Note over EM: Spawns background CommitEpisodeThread
        EM->>LLM: ask_ai_general(Summarize user actions prompt)
        LLM-->>EM: Returns JSON summary details
        EM->>LLM: generate_embeddings(summary + project)
        LLM-->>EM: Returns float array embedding
        EM->>DB: INSERT INTO episodic_memories
        Note over EM: Creates new empty EpisodeState
    end
```

### Episodic Commit Conditions
The current context window is committed asynchronously to the database when:
1. **Activity Transition**: `DesktopContextManager` reports a change in foreground application.
2. **Context Shift**:
   - Transitioning from coding editors (VS Code) to other apps.
   - Transitioning from web browser research windows to other apps.
   - The application has changed and the active segment duration exceeds `60 seconds`.
3. **Shutdown Event**: Calling `assistant.stop()` commits the remaining buffer using reason `"Assistant session ended"`.

---

## 3. Semantic Search & Cosine Similarity

To retrieve relevant memories, Buddy performs real-time local semantic matches inside `retrieve_relevant_memories()`:

```mermaid
flowchart TD
    Query[User Query Text] --> A[AI Gateway: generate_embeddings]
    A --> B[Query Vector Array]
    B --> C[Read all records from episodic_memories]
    C --> D[Parse JSON embedding column to float arrays]
    D --> E[Calculate Cosine Similarity in Python memory]
    E --> F{Score >= Threshold 0.70}
    F -->|Yes| G[Sort Descending & Capped at Limit 5]
    F -->|No| H[Filter Out]
    G --> I[Format and Inject into Prompt Template]
```

### Mathematical Formula
Cosine similarity is calculated inside `memory/episodic_memory.py` as:

$$\text{Similarity}(A, B) = \frac{A \cdot B}{\|A\| \|B\|} = \frac{\sum_{i=1}^{n} A_i B_i}{\sqrt{\sum_{i=1}^{n} A_i^2} \sqrt{\sum_{i=1}^{n} B_i^2}}$$

If the query vector or record vector is empty, or the dimensions do not match, similarity returns `0.0`.
All retrieved records are sorted descending by similarity, and only the top `5` records exceeding the threshold of `0.70` are injected.
