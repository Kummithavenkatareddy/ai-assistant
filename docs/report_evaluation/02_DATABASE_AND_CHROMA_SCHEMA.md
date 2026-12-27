# 4.8 Database design

SAM uses SQLite to retain task state, approvals, conversation history and memory records. A task is identified by task_id and associated with a session. Its canonical record stores the goal, active plan and version, checkpoints, verified artifacts and recovery state. Versioned task plans preserve prior instructions when a correction supersedes an earlier plan. Modification requests record the expected version, requested change and result. Task events provide a chronological record of execution.

An execution attempt links the task to the operation, resource, argument digest and lease. A trusted approval records the requesting session, plan version, step, decision and lifecycle timestamps. This structure lets the application check whether a decision still applies after a correction. Reconciliation fields distinguish an uncertain invocation from a completed operation. Conversation sessions and summaries retain interaction context. Episodic memories and task episode strategies are stored separately.

SQLite holds the authoritative persistent memory records. ChromaDB provides a secondary similarity index keyed by memory_id. SAM opens a local PersistentClient and creates or retrieves the persistent_memories collection with cosine distance. Its default sam-dense-v1 encoder (version 1.0.0) forms a normalized 384-dimensional vector from concept keywords, hashed tokens and character features. This is a deterministic feature encoder, not a trained neural embedding model. Each vector carries the memory identifier, embedding version, model name, dimension and update time, with optional scalar metadata. The store supports upsert, lookup, deletion and similarity search. Search can restrict candidate IDs, converts cosine distance to similarity, checks dimension and ranks results above a minimum score. Defaults are ten results and a similarity threshold of 0.05.

## Implementation evidence

persistence/database.py:91–230 resolves task, memory, contact and vector paths. An explicit vector location or database-derived location can override SAM_VECTOR_DIR and the SAM_DATA_DIR/database/chroma convention. The repository default is database/chroma outside testing. The probe used a fresh SAM_VECTOR_DIR under the disposable data root. memory/retrieval/vector_store.py:32–99,99–149,223–242,261–333 and memory/embeddings/embedding_provider.py:77–159 implement these operations. memory/storage/sqlite_store.py:86–109,169–188 records and retrieves durable items.

The isolated probe initialized ChromaDB, inserted one synthetic memory, returned a vector of length 384, found the same ID at similarity 1.0, then deleted it and counted zero records (traces/vector.json). This confirms activation in the probe. No production memory records were read, and there is no inference about continuous use during chat.

The schema below was obtained by applying persistence/migrations/v001_task_approval_schema.py:434, v002_contacts_schema.py:54 and v003_memory_schema.py:376–397 through runner.py:81 onward to fresh SQLite files. Each domain has a schema_migrations ledger. Relationships described above are logical unless a constraint is listed in traces/schema.json, which contains the full column and foreign key inventories. An asterisk marks a primary key in that trace.

| Domain | Table | Primary key | Fields |
| --- | --- | --- | --- |
| tasks | tasks | task_id | workflow_id, action, status, created_at, updated_at, terminal_at |
| tasks | canonical_tasks | task_id | session_id, conversation_id, parent_task_id, goal, intent, status, priority, current_milestone, current_state, variables, constraints, required_resources, active_agent, active_tool, pending_question, pending_user_input, pending_input_schema, waiting_reason, waiting_since, resumable, checkpoints, verified_artifacts, recovery_state, retry_count, task_deadline, context_version, task_version, created_at, updated_at, completed_at, active_plan_id, active_plan_version, modification_pending |
| tasks | task_executions | execution_id | task_id, execution_owner, status, started_at, finished_at |
| tasks | task_events | event_id | task_id, execution_id, event_type, timestamp, payload |
| tasks | pending_workflows | workflow_id | task_id, expected_slot, state, updated_at |
| tasks | browser_task_contexts | task_id | goal_id, browser_session_id, profile_id, context_id, task_tab_id, page_id, goal, status, current_milestone, completed_milestones, pending_milestones, variables, constraints, decisions, recent_actions, last_observation_summary, last_verified_state, checkpoints, pending_user_action, recovery_state, current_url, current_page_identity, active_tab_id, timestamps, page_interaction_mode, destination_verification, platform_discovery, observation_fingerprint, created_at, updated_at |
| tasks | browser_task_checkpoints | checkpoint_id | task_id, milestone, state, variables, current_url, page_identity, decision, verification_result, timestamp |
| tasks | browser_task_events | event_id | task_id, milestone, action, target, result, verification, timestamp |
| tasks | trusted_approvals | approval_id | task_id, parent_task_id, step_id, plan_id, plan_version, attempt_id, request_id, confirmation_id, session_id, turn_id, agent_identity, tool_name, operation, resource_type, canonical_resource_id, canonical_arg_digest, canonical_args_json, human_preview_text, risk_level, approval_method, approved_by, resolved_by, resolved_at_utc, reason, status, process_instance_id, created_at_utc, expires_at_utc, approved_at_utc, claimed_at_utc, claimed_by_lease_id, claimed_by_attempt_id, consumed_at_utc |
| tasks | execution_attempts | attempt_id | task_id, lease_id, approval_id, tool_name, operation, canonical_resource_id, canonical_arg_digest, status, process_instance_id, capability_id, capability_token_hash, capability_expires_at_utc, invoked_at_utc, completed_at_utc, error_type, error_message, reconciliation_status, reconciled_at_utc |
| tasks | approval_audit_log | entry_id | sequence_number, timestamp_utc, event_type, task_id, attempt_id, approval_id, process_instance_id, details_json, prev_hash, entry_hash |
| tasks | task_plans | plan_id | task_id, version, status, plan_data, created_at, updated_at, superseded_by_plan_id, modification_request_id, fenced_at, activated_at, is_active, reconciled_summary_json |
| tasks | task_dispatch_claims | claim_id | task_id, step_id, attempt_id, worker_id, claim_timestamp, lease_expiry, generation, status, created_at, updated_at |
| tasks | task_modification_requests | modification_request_id | task_id, session_id, expected_plan_id, expected_plan_version, status, request_json, result_json, created_at, updated_at |
| contacts | contacts | id | name, phone, aliases, phone_verified, source |
| memory | persistent_memories | memory_id | memory_type, key, value, content, entity_id, user_id, source, confidence, importance, created_at, updated_at, last_accessed_at, access_count, status, version, embedding_version, sensitivity, superseded_by, metadata |
| memory | memory_tombstones | memory_id | deleted_at, reason |
| memory | contacts | id | name, relation, notes, created_at, updated_at |
| memory | preferences | id | key, value, updated_at |
| memory | shortcuts | id | name, target, description, created_at, updated_at |
| memory | history | id | command, action, params, result, timestamp |
| memory | projects | id | name, objective, status, created_at, updated_at |
| memory | project_tasks | id | project_id, task_text, status, created_at, updated_at |
| memory | session_summaries | id | summary_text, achievements, next_suggested_task, timestamp |
| memory | working_memories | id | project_name, content, importance, frequency, is_pinned, created_at, updated_at |
| memory | vision_history | id | timestamp, question, active_app, analysis, provider, metrics |
| memory | episodic_memories | id | timestamp, summary, people, applications, project, websites, topic, duration, importance, emotion, follow_up, embedding |
| memory | daily_summaries | id | date, summary_text, timestamp |
| memory | conversation_sessions | session_id | conversation_id, active_topic, user_mood, turns, last_active_at |
| memory | task_episode_strategies | episode_id | task_type, goal, summary, successful_strategy, tool_sequence, outcome, lessons_learned, timestamp |
| memory | semantic_knowledge | record_id | concept, category, content, related_entities, confidence, source, timestamp |
| memory | user_preferences | preference_id | key, category, value, applicable_tools, applicable_intents, timestamp |
