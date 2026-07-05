# Sequence Diagrams Library

This document compiles the complete collection of Mermaid sequence diagrams capturing the control flows, lifecycles, and pipelines of the Buddy AI Assistant.

---

## 1. Application Startup Sequence

Shows the step-by-step launch process from CLI initialization to tray loading and first greeting.

```mermaid
sequenceDiagram
    autonumber
    actor Dev as Developer
    participant Main as main.py
    participant AM as AssistantManager
    participant DCM as DesktopContextManager
    participant WWS as WakeWordSupervisor
    participant PE as ProactiveEngine
    participant WS as FastAPI WS Server
    participant Tray as TrayService
    participant Client as Frontend client

    Dev->>Main: python main.py
    Main->>AM: start()
    
    AM->>DCM: start() (spawns DesktopContextPollingThread)
    AM->>DCM: subscribe(get_episodic_memory_manager().handle_context_changed)
    
    AM->>WWS: start() (spawns AssistantLoopThread & SupervisorMonitor)
    AM->>PE: start() (spawns ProactiveEngineThread)
    
    Main->>WS: spawn UvicornServerThread
    Note over WS: lifespan startup (Broadcaster Task + HealthCheckThread)
    
    Main->>Tray: start() (blocks on system tray Icon.run())
    
    Client->>WS: Connect WebSocket (/ws)
    WS->>AM: trigger_startup_greeting()
    Note over AM: spawns StartupGreetingThread
    AM->>Client: Emit STARTUP_GREETING & SESSION_ANALYZED
    AM->>Client: speak("Hey Reddy...") & Enter Conversation Mode
```

---

## 2. Application Shutdown Sequence

Documents the structured teardown sequence of threads, connections, and database writes.

```mermaid
sequenceDiagram
    autonumber
    actor User as Reddy
    participant Tray as TrayService
    participant AM as AssistantManager
    participant DCM as DesktopContextManager
    participant EM as EpisodicMemoryManager
    participant WWS as WakeWordSupervisor
    participant PE as ProactiveEngine
    participant WS as FastAPI WS Server
    participant Main as main.py

    User->>Tray: Select "Quit" from tray menu
    Tray->>AM: stop()
    
    AM->>AM: stop_conversation_mode() (if active)
    AM->>DCM: stop() (joins DesktopContextPollingThread)
    
    AM->>EM: commit_current_episode("Assistant session ended")
    Note over EM: Spawns background thread & writes SQLite records
    AM->>EM: generate_daily_summary()
    Note over EM: Compiles day's markdown log in SQLite daily_summaries
    
    AM->>WWS: stop() (flags AssistantLoopThread & supervisor to exit)
    AM->>PE: stop() (flags ProactiveEngineThread to exit)
    
    AM-->>Tray: stop() done
    Tray->>Tray: icon.stop() (unblocks Main Thread loop)
    
    Note over Main: exit TrayService.start()
    Main->>Main: sys.exit(0)
```

---

## 3. Voice & Conversation Flow

Shows the process of wake-up greetings, Continuous Listening, and CHAT vs. ACTION routing.

```mermaid
sequenceDiagram
    autonumber
    actor User as Reddy
    participant WWD as WakeWordDetector
    participant AM as AssistantManager
    participant VAD as SileroVAD
    participant STT as WhisperModel
    participant CM as ConversationManager
    participant SW as SpeechWorker

    Note over WWD: Active in background
    User->>WWD: Speaks "Hey Jarvis"
    WWD->>AM: Wake Word detected
    AM->>AM: start_conversation_mode()
    AM->>SW: speak("Yes?") (if greeting cooldown is active)
    
    loop Conversation Mode (Continuous Listening)
        AM->>VAD: listen() (captures mic stream)
        User->>VAD: Speaks command / chat
        VAD-->>AM: Speech segment completed
        AM->>STT: transcribe(clean_audio)
        STT-->>AM: Returns transcribed text
        
        AM->>CM: process_message(transcript)
        CM->>CM: Classify CHAT vs ACTION
        
        alt is CHAT
            CM-->>AM: Returns response text
            AM->>SW: speak(response)
        else is ACTION
            CM-->>AM: Route command to ExecutiveAgent
            Note over AM: Launches Goal Planning & Executor
        end
    end
    Note over AM: Inactivity timeout (300s) -> stop_conversation_mode()
```

---

## 4. Multi-Step Action Execution Flow

Traces compound commands processing through splitting, dependency injection, and execution.

```mermaid
sequenceDiagram
    autonumber
    participant EA as ExecutiveAgent
    participant WP as WorkflowPlanner
    participant WE as WorkflowEngine
    participant AE as ActionExecutor
    participant SW as SpeechWorker

    EA->>WP: build_workflow(task)
    Note over WP: Split on connectors (and/then/followed by)<br/>Resolve via IntentRouter/RuleEngine
    WP-->>EA: Returns steps list (with dependencies & output keys)
    
    EA->>WE: execute_workflow(workflow, ActionExecutor, context)
    
    loop Every step in workflow
        Note over WE: Check dependencies complete
        WE->>AE: execute(step)
        
        alt Risk Evaluator blocks
            AE->>SW: speak("Action is restricted")
        else Risk == CONFIRMATION_REQUIRED
            AE->>SW: speak("Proceed?")
            Note over AE: listen_quick() for yes/no
            alt User cancels
                AE-->>WE: returns "cancelled"
            end
        else Normal Route
            AE->>SW: speak("Running action...")
            Note over AE: Dispatch app launch / WhatsApp / terminal
            AE-->>WE: returns status ("success" / "failure")
        end
        
        alt Step failed
            Note over WE: Retry step once after 1.0s delay
        end
        
        alt Step is OPEN_APP
            Note over WE: Block loop for 2.0s (Windows process stabilization)
        end
    end
    WE-->>EA: Returns step summary dictionary
```

---

## 5. Memory Retrieval & Semantic Search

Maps prompt context injection during dialogue parsing.

```mermaid
sequenceDiagram
    autonumber
    participant CM as ConversationManager
    participant DB as SQLite Database
    participant GW as AI Gateway (Embeddings)
    participant EM as EpisodicMemoryManager

    CM->>DB: history.recent(10)
    DB-->>CM: Return recent commands list
    
    CM->>DB: get_ranked_memories(user_input)
    DB-->>CM: Return keyword-matched working memory rows
    
    CM->>EM: retrieve_relevant_memories(user_input)
    EM->>GW: generate_embeddings(user_input)
    GW-->>EM: Returns query vector array
    EM->>EM: Calculate Cosine Similarity against DB vectors
    EM-->>CM: Return top 5 memories exceeding 0.70 threshold
    
    Note over CM: Combines blocks into prompt template
```

---

## 6. Proactive Suggestion & Feedback Loop

Illustrates the Attention Engine observation check and user feedback scoring system.

```mermaid
sequenceDiagram
    autonumber
    participant PE as ProactiveEngine
    participant DCM as DesktopContextManager
    participant LLM as AI Gateway / LLM
    participant AM as AssistantManager
    participant SW as SpeechWorker

    loop Observation Check (every 5.0 seconds)
        PE->>DCM: Read current context dict
        alt Urgent alert (Battery < 20% OR offline OR CPU > 90%)
            PE->>SW: speak("Battery low...", urgent=true)
        else Standard Suggestion (every 120s)
            PE->>LLM: _run_llm_proactivity_check(context)
            LLM-->>PE: Returns JSON (should_speak, text, importance, confidence)
            Note over PE: Score = importance * confidence
            alt Score > interruption_threshold (default 0.70)
                PE->>AM: trigger_proactive_suggestion(text)
                AM->>SW: speak(suggestion_text)
                AM->>AM: listen_quick(timeout=5s)
                alt Positive Response ("yes", "sure")
                    AM->>PE: record_feedback("accepted")
                    Note over PE: Threshold decreases by 0.05 (min 0.40)
                    AM->>SW: speak("Okay, let's do that.")
                else Negative Response ("no", "dismiss")
                    AM->>PE: record_feedback("dismissed")
                    Note over PE: Threshold increases by 0.05 (max 0.95)
                    AM->>SW: speak("No problem.")
                else Ignored Timeout (no response)
                    AM->>PE: record_feedback("ignored")
                    Note over PE: Threshold increases by 0.02
                end
            end
        end
    end
```

---

## 7. Executive Agent Goal Replanning

Captures the automated task queue recovery system.

```mermaid
sequenceDiagram
    autonumber
    participant EA as ExecutiveAgent
    participant WE as WorkflowEngine
    participant LLM as AI Gateway / LLM
    participant SW as SpeechWorker

    Note over EA: Processing task queue
    EA->>WE: execute_workflow(failed_task)
    WE-->>EA: Returns fail status
    Note over EA: Task failed!
    EA->>LLM: _replan_on_failure(failed_task, summary)
    LLM-->>EA: Returns JSON (recoverable, reasoning, new_tasks)
    
    alt Recoverable is true
        EA->>SW: speak(reasoning)
        EA->>EA: Prepend new_tasks to remaining task_queue
        Note over EA: Resume execution loop thread
    else Recoverable is false
        Note over EA: State = FAILED
        EA->>SW: speak("I couldn't recover. Goal failed.")
        Note over EA: Terminate loop thread
    end
```
