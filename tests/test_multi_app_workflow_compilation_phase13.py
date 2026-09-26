"""
Phase 13 Test Suite: Multi-App Workflow Compilation & Capability Resolution.

Validates:
A. Registered application capability resolves correctly.
B. Registered application with unsupported action is rejected/clarified.
C. Unregistered application does not automatically become trusted.
D. Valid single-application workflow compiles.
E. Valid multi-application workflow compiles.
F. Missing capability prevents compilation.
G. Missing required input creates a workflow waiting state rather than executing partial work.
H. Dependency ordering is preserved.
I. Dependency cycle is rejected.
J. Step without executor is rejected.
K. Critical step without appropriate verification is rejected.
L. WhatsApp confirmation remains mandatory.
M. Workflow compilation performs zero side effects.
N. Compiled workflow can be handed to the existing workflow engine.
O. Existing direct commands still use SamHarness.
P. Existing conversation path remains unchanged.
Q. Existing task ownership tests remain unchanged.
R. Existing Spotify workflow remains functional.
S. Existing WhatsApp workflow remains functional.
"""

import pytest
from unittest.mock import MagicMock, patch

from core.capability_registry import (
    CapabilityRegistry,
    ApplicationRegistrationType,
    CapabilityActionSpec,
    ApplicationCapability,
)
from core.workflow_compiler import (
    WorkflowCompiler,
    CompiledWorkflow,
    CompiledStep,
    DataBinding,
    WorkflowCompilationStatus,
)
from core.workflow_engine import execute_compiled_workflow
from core.orchestrator import (
    Orchestrator,
    OrchestrationDecisionType,
    ExecutionRoute,
    ExecutionMode,
)


@pytest.fixture(autouse=True)
def clean_registry():
    CapabilityRegistry.reset_instance()
    yield
    CapabilityRegistry.reset_instance()


# ---------------------------------------------------------------------------
# Test A: Registered application capability resolves correctly
# ---------------------------------------------------------------------------
def test_a_registered_application_capability_resolves():
    registry = CapabilityRegistry.get_instance()
    
    # Spotify
    reg_type, cap, canonical = registry.resolve_application("spotify")
    assert reg_type == ApplicationRegistrationType.REGISTERED_APPLICATION
    assert cap is not None
    assert canonical == "spotify"
    assert cap.supports_action("open")
    assert cap.supports_action("play")
    assert cap.supports_action("verify_playback")

    # WhatsApp alias
    reg_type, cap, canonical = registry.resolve_application("whats app")
    assert reg_type == ApplicationRegistrationType.REGISTERED_APPLICATION
    assert canonical == "whatsapp"
    assert cap.supports_action("send_message")
    assert cap.supports_action("compose_message")

    # Chrome / Browser
    reg_type, cap, canonical = registry.resolve_application("browser")
    assert reg_type == ApplicationRegistrationType.REGISTERED_APPLICATION
    assert canonical == "chrome"
    assert cap.supports_action("search")
    assert cap.supports_action("extract_result")


# ---------------------------------------------------------------------------
# Test B: Registered application with unsupported action is rejected
# ---------------------------------------------------------------------------
def test_b_registered_application_unsupported_action_rejected():
    compiler = WorkflowCompiler()
    
    # Spotify does not have a "send_email" action
    raw_steps = [
        {
            "step_id": "step_1",
            "application": "spotify",
            "action": "send_email",
            "inputs": {"to": "someone@example.com"}
        }
    ]
    compiled = compiler.compile_workflow("Send email via spotify", raw_steps)
    assert compiled.status == WorkflowCompilationStatus.UNSUPPORTED_CAPABILITY
    assert "unsupported on registered app" in compiled.error_reason.lower()


# ---------------------------------------------------------------------------
# Test C: Unregistered application does not automatically become trusted
# ---------------------------------------------------------------------------
def test_c_unregistered_application_not_automatically_trusted():
    registry = CapabilityRegistry.get_instance()
    compiler = WorkflowCompiler()

    # Even if AppResolver were to find a random exe on disk via fuzzy matching,
    # it must NOT grant deep capabilities like 'send_message' or 'transfer_funds'
    with patch.object(registry.app_resolver, "resolve", return_value=("C:\\Fake\\some_unregistered_app.exe", 0.9, "Start Menu Shortcut")):
        reg_type, cap, canonical = registry.resolve_application("some_unregistered_app")
        assert reg_type == ApplicationRegistrationType.UNREGISTERED_APPLICATION
        assert cap is not None
        # Only generic open is allowed on unregistered apps, no deep actions
        assert cap.supports_action("open") is True
        assert cap.supports_action("send_message") is False
        assert cap.supports_action("play_song") is False

        # Attempting to compile a deep action on unregistered app fails safely
        raw_steps = [
            {
                "step_id": "step_1",
                "application": "some_unregistered_app",
                "action": "send_message",
                "inputs": {"recipient": "Alice", "message": "Hi"}
            }
        ]
        compiled = compiler.compile_workflow("Send via unknown app", raw_steps)
        assert compiled.status == WorkflowCompilationStatus.UNSUPPORTED_CAPABILITY
        assert "unregistered" in compiled.error_reason.lower()


# ---------------------------------------------------------------------------
# Test D: Valid single-application workflow compiles
# ---------------------------------------------------------------------------
def test_d_valid_single_application_workflow_compiles():
    compiler = WorkflowCompiler()
    
    raw_steps = [
        {"step_id": "s1", "application": "spotify", "action": "open", "inputs": {}},
        {"step_id": "s2", "application": "spotify", "action": "verify_ready", "depends_on": ["s1"]},
        {"step_id": "s3", "application": "spotify", "action": "search", "inputs": {"query": "Daft Punk"}, "depends_on": ["s2"]},
        {"step_id": "s4", "application": "spotify", "action": "play", "depends_on": ["s3"]},
        {"step_id": "s5", "application": "spotify", "action": "verify_playback", "depends_on": ["s4"]},
    ]
    
    compiled = compiler.compile_workflow("Play Daft Punk on Spotify", raw_steps)
    assert compiled.status == WorkflowCompilationStatus.COMPILED
    assert len(compiled.steps) == 5
    assert compiled.is_multi_app is False
    assert compiled.execution_order == ["s1", "s2", "s3", "s4", "s5"]
    assert compiled.get_step("s3").provided_inputs["query"] == "Daft Punk"


# ---------------------------------------------------------------------------
# Test E: Valid multi-application workflow compiles
# ---------------------------------------------------------------------------
def test_e_valid_multi_application_workflow_compiles():
    compiler = WorkflowCompiler()
    
    # "Open browser, search for weather, then send the result to Rahul on WhatsApp"
    raw_steps = [
        {
            "step_id": "step_browser_open",
            "application": "chrome",
            "action": "open",
            "inputs": {}
        },
        {
            "step_id": "step_browser_search",
            "application": "chrome",
            "action": "search",
            "inputs": {"query": "weather in Tokyo"},
            "depends_on": ["step_browser_open"]
        },
        {
            "step_id": "step_browser_extract",
            "application": "chrome",
            "action": "extract_result",
            "inputs": {"query": "weather in Tokyo"},
            "depends_on": ["step_browser_search"]
        },
        {
            "step_id": "step_wa_contact",
            "application": "whatsapp",
            "action": "resolve_contact",
            "inputs": {"recipient": "Rahul"},
            "depends_on": []
        },
        {
            "step_id": "step_wa_compose",
            "application": "whatsapp",
            "action": "compose_message",
            "inputs": {"recipient": "Rahul"},
            "data_bindings": [
                {
                    "source_step_id": "step_browser_extract",
                    "output_field": "extracted_text",
                    "target_input_name": "message"
                }
            ],
            "depends_on": ["step_wa_contact"]
        },
        {
            "step_id": "step_wa_confirm",
            "application": "whatsapp",
            "action": "request_confirmation",
            "inputs": {"recipient": "Rahul"},
            "data_bindings": [
                {
                    "source_step_id": "step_browser_extract",
                    "output_field": "extracted_text",
                    "target_input_name": "message"
                }
            ],
            "depends_on": ["step_wa_compose"]
        },
        {
            "step_id": "step_wa_send",
            "application": "whatsapp",
            "action": "send_message",
            "inputs": {"recipient": "Rahul"},
            "data_bindings": [
                {
                    "source_step_id": "step_browser_extract",
                    "output_field": "extracted_text",
                    "target_input_name": "message"
                }
            ],
            "depends_on": ["step_wa_confirm"]
        },
        {
            "step_id": "step_wa_verify",
            "application": "whatsapp",
            "action": "verify_delivery",
            "inputs": {"recipient": "Rahul"},
            "depends_on": ["step_wa_send"]
        }
    ]
    
    compiled = compiler.compile_workflow("Search weather and WhatsApp Rahul", raw_steps)
    assert compiled.status == WorkflowCompilationStatus.COMPILED
    assert compiled.is_multi_app is True
    assert compiled.requires_confirmation is True
    assert len(compiled.steps) == 8
    
    # Verify data binding and dependency propagation
    compose_step = compiled.get_step("step_wa_compose")
    assert len(compose_step.input_bindings) == 1
    assert compose_step.input_bindings[0].source_step_id == "step_browser_extract"
    assert "step_browser_extract" in compose_step.depends_on


# ---------------------------------------------------------------------------
# Test F: Missing capability prevents compilation
# ---------------------------------------------------------------------------
def test_f_missing_capability_prevents_compilation():
    compiler = WorkflowCompiler()
    
    raw_steps = [
        {"step_id": "s1", "application": "non_existent_app_xyz", "action": "do_something", "inputs": {}}
    ]
    compiled = compiler.compile_workflow("Invalid app workflow", raw_steps)
    assert compiled.status == WorkflowCompilationStatus.UNSUPPORTED_CAPABILITY
    assert "unregistered and unsupported" in compiled.error_reason.lower()


# ---------------------------------------------------------------------------
# Test G: Missing required input creates clarification state rather than partial execution
# ---------------------------------------------------------------------------
def test_g_missing_required_input_creates_clarification_state():
    compiler = WorkflowCompiler()
    
    # whatsapp.send_message requires recipient and message
    raw_steps = [
        {
            "step_id": "step_wa_send",
            "application": "whatsapp",
            "action": "send_message",
            "inputs": {"recipient": "Alice"}  # Missing "message"
        }
    ]
    compiled = compiler.compile_workflow("Send message to Alice", raw_steps)
    assert compiled.status == WorkflowCompilationStatus.CLARIFICATION_REQUIRED
    assert "step_wa_send" in compiled.missing_inputs
    assert "message" in compiled.missing_inputs["step_wa_send"]


# ---------------------------------------------------------------------------
# Test H: Dependency ordering is preserved
# ---------------------------------------------------------------------------
def test_h_dependency_ordering_preserved():
    compiler = WorkflowCompiler()
    
    # Input steps defined in reverse topological order
    raw_steps = [
        {"step_id": "step_c", "application": "word", "action": "type_text", "inputs": {"text": "hello"}, "depends_on": ["step_b"]},
        {"step_id": "step_b", "application": "word", "action": "open", "depends_on": ["step_a"]},
        {"step_id": "step_a", "application": "word", "action": "close"},
    ]
    compiled = compiler.compile_workflow("Reverse defined workflow", raw_steps)
    assert compiled.status == WorkflowCompilationStatus.COMPILED
    assert compiled.execution_order == ["step_a", "step_b", "step_c"]


# ---------------------------------------------------------------------------
# Test I: Dependency cycle is rejected
# ---------------------------------------------------------------------------
def test_i_dependency_cycle_rejected():
    compiler = WorkflowCompiler()
    
    # Cycle: step_1 -> step_2 -> step_1
    raw_steps = [
        {"step_id": "step_1", "application": "chrome", "action": "open", "depends_on": ["step_2"]},
        {"step_id": "step_2", "application": "chrome", "action": "search", "inputs": {"query": "cats"}, "depends_on": ["step_1"]},
    ]
    compiled = compiler.compile_workflow("Cyclic workflow", raw_steps)
    assert compiled.status == WorkflowCompilationStatus.VALIDATION_FAILED
    assert "cycle detected" in compiled.error_reason.lower()


# ---------------------------------------------------------------------------
# Test J: Step without executor is rejected
# ---------------------------------------------------------------------------
def test_j_step_without_executor_rejected():
    compiler = WorkflowCompiler()
    
    # Intentionally override with empty executor
    raw_steps = [
        {"step_id": "step_1", "application": "word", "action": "open", "executor_delegate": ""}
    ]
    compiled = compiler.compile_workflow("No executor step", raw_steps)
    assert compiled.status == WorkflowCompilationStatus.VALIDATION_FAILED
    assert "lacks an executor delegate" in compiled.error_reason.lower()


# ---------------------------------------------------------------------------
# Test K: Critical step without verification is rejected
# ---------------------------------------------------------------------------
def test_k_critical_step_without_verification_rejected():
    compiler = WorkflowCompiler()
    
    # Override critical step with empty verification strategy
    raw_steps = [
        {"step_id": "step_1", "application": "spotify", "action": "open", "verification_strategy": ""}
    ]
    compiled = compiler.compile_workflow("No verification step", raw_steps)
    assert compiled.status == WorkflowCompilationStatus.VALIDATION_FAILED
    assert "lacks a verification strategy" in compiled.error_reason.lower()


# ---------------------------------------------------------------------------
# Test L: WhatsApp confirmation remains mandatory
# ---------------------------------------------------------------------------
def test_l_whatsapp_confirmation_mandatory():
    compiler = WorkflowCompiler()
    
    raw_steps = [
        {
            "step_id": "wa_send",
            "application": "whatsapp",
            "action": "send_message",
            "inputs": {"recipient": "Bob", "message": "Are you coming?"}
        }
    ]
    compiled = compiler.compile_workflow("Send whatsapp to Bob", raw_steps)
    assert compiled.status == WorkflowCompilationStatus.COMPILED
    assert compiled.requires_confirmation is True
    send_step = compiled.get_step("wa_send")
    assert send_step.requires_confirmation is True


# ---------------------------------------------------------------------------
# Test M: Workflow compilation performs zero side effects
# ---------------------------------------------------------------------------
def test_m_compilation_performs_zero_side_effects():
    compiler = WorkflowCompiler()
    
    with patch("subprocess.Popen") as mock_popen, \
         patch("os.system") as mock_os_system:
        
        raw_steps = [
            {"step_id": "s1", "application": "spotify", "action": "open"},
            {"step_id": "s2", "application": "spotify", "action": "play"},
        ]
        compiled = compiler.compile_workflow("Test zero side effect", raw_steps)
        
        assert compiled.status == WorkflowCompilationStatus.COMPILED
        mock_popen.assert_not_called()
        mock_os_system.assert_not_called()


# ---------------------------------------------------------------------------
# Test N: Compiled workflow can be handed to the existing workflow engine
# ---------------------------------------------------------------------------
def test_n_compiled_workflow_executes_in_workflow_engine():
    compiler = WorkflowCompiler()
    
    raw_steps = [
        {
            "step_id": "step_search",
            "application": "chrome",
            "action": "search",
            "inputs": {"query": "AI news"}
        },
        {
            "step_id": "step_compose",
            "application": "whatsapp",
            "action": "compose_message",
            "inputs": {"recipient": "Rahul"},
            "data_bindings": [
                {
                    "source_step_id": "step_search",
                    "output_field": "search_result",
                    "target_input_name": "message"
                }
            ],
            "depends_on": ["step_search"]
        }
    ]
    compiled = compiler.compile_workflow("Search and compose", raw_steps)
    assert compiled.status == WorkflowCompilationStatus.COMPILED

    # Mock executor that captures executed steps
    executed_steps = []
    class MockExecutor:
        def execute_compiled_step(self, step: CompiledStep):
            executed_steps.append((step.step_id, dict(step.provided_inputs)))
            return {"status": "success", "outputs": {"search_result": "Breaking AI discoveries!"}}

    result = execute_compiled_workflow(compiled, executor=MockExecutor())
    assert result["status"] == "SUCCESS"
    assert len(executed_steps) == 2
    assert executed_steps[0][0] == "step_search"
    assert executed_steps[1][0] == "step_compose"
    # Verify data binding passed "Breaking AI discoveries!" into compose step inputs
    assert executed_steps[1][1]["message"] == "Breaking AI discoveries!"


from core.pending_interaction import get_pending_interaction_manager, PendingInteraction
from core.orchestrator import get_orchestrator


# ---------------------------------------------------------------------------
# Test O: Existing direct commands still use SamHarness
# ---------------------------------------------------------------------------
def test_o_existing_direct_commands_use_samharness():
    orchestrator = get_orchestrator()
    decision = orchestrator.process_turn("Open Spotify", source="TEXT")
    
    assert decision.decision_type == OrchestrationDecisionType.NEW_TASK
    assert decision.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert decision.execution_mode == ExecutionMode.DIRECT
    assert decision.delegate == "SamHarness"


# ---------------------------------------------------------------------------
# Test P: Existing conversation path remains unchanged
# ---------------------------------------------------------------------------
def test_p_existing_conversation_path_unchanged():
    orchestrator = get_orchestrator()
    decision = orchestrator.process_turn("What is the capital of France?", source="TEXT")
    
    assert decision.decision_type == OrchestrationDecisionType.CONVERSATION
    assert decision.execution_route == ExecutionRoute.CONVERSATION
    assert decision.execution_mode == ExecutionMode.CONVERSATIONAL
    assert decision.delegate == "ConversationManager"


# ---------------------------------------------------------------------------
# Test Q: Existing task ownership tests remain unchanged
# ---------------------------------------------------------------------------
def test_q_existing_task_ownership_unchanged():
    pim = get_pending_interaction_manager()
    pim.clear()
    orchestrator = get_orchestrator()

    pi = PendingInteraction(
        goal_id="goal_wa_q",
        original_request="send a message",
        question="Who would you like to message?",
        missing_slots=["contact", "message"],
        known_entities={"platform": "whatsapp"},
        action="whatsapp_send",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    # 1. User provides matching slot
    decision1 = orchestrator.process_turn("Rahul", source="TEXT")
    assert decision1.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert decision1.filled_slots.get("contact") == "Rahul"

    # 2. Interruption with direct command does not hijack task slot
    decision2 = orchestrator.process_turn("Open Word", source="TEXT")
    assert decision2.decision_type == OrchestrationDecisionType.NEW_TASK
    assert decision2.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND


# ---------------------------------------------------------------------------
# Test R: Existing Spotify workflow remains functional
# ---------------------------------------------------------------------------
def test_r_existing_spotify_workflow_functional():
    orchestrator = get_orchestrator()
    decision = orchestrator.process_turn("Open Spotify and play songs", source="TEXT")
    
    assert decision.decision_type == OrchestrationDecisionType.NEW_TASK
    assert decision.execution_mode == ExecutionMode.PLANNED
    assert decision.execution_route in (ExecutionRoute.WORKFLOW, ExecutionRoute.APPLICATION_ACTION, ExecutionRoute.COMPLEX_TASK)


# ---------------------------------------------------------------------------
# Test S: Existing WhatsApp workflow remains functional
# ---------------------------------------------------------------------------
def test_s_existing_whatsapp_workflow_functional():
    orchestrator = get_orchestrator()
    decision = orchestrator.process_turn("Send Rahul a WhatsApp message saying hello", source="TEXT")
    
    assert decision.decision_type == OrchestrationDecisionType.NEW_TASK
    assert decision.execution_mode == ExecutionMode.PLANNED
    assert decision.execution_route in (ExecutionRoute.WORKFLOW, ExecutionRoute.APPLICATION_ACTION, ExecutionRoute.COMPLEX_TASK)

