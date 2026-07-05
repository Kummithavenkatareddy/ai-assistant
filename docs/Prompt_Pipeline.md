# Prompt Assembly & Context Injection Pipeline

This document details the prompt engineering pipeline of the Buddy AI Assistant. It maps how user inputs are merged with real-time OS context, database memories, and history records to construct the final prompts sent to the LLM.

---

## 1. Prompt Assembly Pipeline

Buddy constructs a structured context window for every conversation and planning query. This pipeline operates deterministically inside the `ConversationManager` and `ExecutiveAgent` subsystems.

```mermaid
flowchart TD
    UserQuery[User Command Text] --> contextCollector[Gather OS Context]
    contextCollector --> foregroundWindow[Foreground App & Window Title]
    contextCollector --> browserDetails[Browser URL & Tab Title]
    contextCollector --> ideDetails[VS Code Workspace & File]
    contextCollector --> sysMetrics[CPU, RAM, Battery, Network]
    
    UserQuery --> dbCollector[Gather Database Context]
    dbCollector --> workingMems[get_ranked_memories - Top 5]
    dbCollector --> episodicMems[retrieve_relevant_memories - Top 5 via Cosine Similarity]
    dbCollector --> cmdHistory[Recent Actions Log - Top 10]
    dbCollector --> sessionSummaries[Recent Work Sessions - Top 3]
    dbCollector --> contactsShortcuts[Contacts Fact Cards & Shortcuts]
    
    foregroundWindow & browserDetails & ideDetails & sysMetrics & workingMems & episodicMems & cmdHistory & sessionSummaries & contactsShortcuts --> promptBuilder[Format Prompt Template]
    
    promptBuilder --> systemPrompt[Prepend System Prompt Instructions]
    systemPrompt --> conversationSummary[Inject running Conversation Summary]
    conversationSummary --> recentHistory[Inject capped Chat History - Top 12 messages]
    recentHistory --> mergeQuery[Append current User Input]
    mergeQuery --> finalPrompt[Final Compiled Prompt Payload]
    finalPrompt --> llmGateway[AI Gateway / LLM Generation]
```

---

## 2. Prompt Layout & Structure

The final prompt payload is compiled using a strict hierarchy, ensuring the LLM receives the system guidelines first, followed by real-time context, relevant facts, and finally the active command:

| Order | Block Name | Source Module / Target Database | Description / Key Keys |
| :--- | :--- | :--- | :--- |
| **1** | System Prompt | `SYSTEM_PROMPT` in `ConversationManager` | Directs personality rules, classification rules (`CHAT` vs. `ACTION`), and JSON schema structures. |
| **2** | Active Project | `ProjectTracker.active_project_name` | Name of the workspace project Reddy is currently working on. |
| **3** | Desktop Context | `DesktopContextManager.get_desktop_context()` | Foreground application name, window title, browser URL, VS Code workspace file, and metrics (CPU, RAM, battery, network). |
| **4** | Screen Context | `VisionManager.get_screen_context()` | Details of the last analyzed screenshot (application, screen type, error details, and summary). |
| **5** | Working Memories | SQLite `working_memories` table | Top 5 keywords-matched working memory segments. |
| **6** | Episodic memories | SQLite `episodic_memories` table | Top 5 semantic experiences matches using cosine similarity ($\text{Similarity} \ge 0.7$). |
| **7** | Action History | SQLite `history` table | Last 10 executed commands, actions, and results (ordered newest first). |
| **8** | Work Digests | SQLite `session_summaries` table | Last 3 session summary texts, achievements, and next suggested tasks. |
| **9** | Contacts Facts | SQLite `contacts` table | Full facts and relations about mentioned contacts. |
| **10** | Shortcuts | SQLite `shortcuts` table | Map of system paths, folder locations, and custom commands. |
| **11** | Chat History | `ConversationManager.messages` | Last 12 messages of the rolling dialogue (User and Assistant turns). |
| **12** | User Input | Microphone / Transcribed Text | The current command to parse. |

---

## 3. Context Truncation & Token Management

To maintain low latency and prevent context window overflow when calling local models (Ollama Llama 3) or APIs (Gemini Flash), Buddy enforces strict limits on context blocks:

1. **Rolling Chat History**: Capped at the last `12 messages` (`ConversationManager.messages = self.messages[-12:]`). Any older logs are discarded from the prompt cache.
2. **Action History Logs**: Capped at the last `10 entries` retrieved from SQLite.
3. **Session Digests**: Capped at the last `3 summaries` retrieved from SQLite.
4. **Working Memories Retrieval**: The keyword-matched memories list is capped at `5 records` (`limit=5`).
5. **Episodic Memory Retrieval**: Similarity searches are limited to `5 records` (`limit=5`) and enforce a hard cosine similarity threshold of `0.7` to exclude irrelevant past experiences.
6. **No-Explain JSON Guard**: Prompt templates contain rules forcing the model to wrap outputs inside structured JSON and bypass conversational boilerplate. This limits completion output tokens, preserving response latency.
