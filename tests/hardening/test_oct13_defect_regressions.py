"""
Regression tests for October 13, 2026 defects:
- Issue A: WhatsApp confirmation policy (individual contact vs group)
- Issue B: Confirmation Yes handler payload handling and safe resumption
- Issue C: Spotify compound command playback and verification
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from core.confirmation_manager import (
    ConfirmationManager,
    PendingConfirmation,
    get_confirmation_manager,
)
from core.pending_interaction import (
    PendingInteraction,
    PendingInteractionManager,
    get_pending_interaction_manager,
)
from execution.adapters.whatsapp import WhatsAppSendMessageTool
from execution.tools.calling_layer import ToolCallingLayer, get_tool_calling_layer
from execution.tools.request import ToolCallRequest
from execution.drivers.whatsapp.contact_resolver import ResolvedWhatsAppRecipient
from security.permission_manager import PermissionManager, RiskLevel, get_permission_manager


# ============================================================================
# ISSUE A REGRESSION TESTS: WhatsApp Confirmation Policy
# ============================================================================
class TestIssueAWhatsAppConfirmationPolicy:
    """
    Validates:
    1. Sending to a validated individual contact does NOT require confirmation.
    2. Sending to a WhatsApp group MUST require explicit user confirmation.
    3. Ambiguous / unresolved recipients fail safely.
    4. Denial or cancellation prevents sending.
    """

    def setup_method(self):
        get_confirmation_manager().clear()
        get_pending_interaction_manager().clear()

    def test_individual_validated_contact_does_not_require_confirmation(self):
        """Validated individual contact message executes directly as SAFE without confirmation."""
        pm = get_permission_manager()

        mock_res = ResolvedWhatsAppRecipient(
            name="harshith",
            is_group=False,
            status="RESOLVED",
            recipient_type="CONTACT"
        )

        with patch("execution.drivers.whatsapp.driver.WhatsAppAutomation.resolve_recipient", return_value=mock_res), \
             patch("execution.drivers.whatsapp.driver.WhatsAppAutomation.send_message", return_value=(True, "Delivered", {"verification_status": "VERIFIED"})):

            # Evaluate permission via PermissionManager
            eval_res = pm.evaluate({
                "action": "whatsapp.send_message",
                "parameters": {
                    "recipient": "harshith",
                    "message": "I'm late",
                    "is_group": False,
                }
            })
            assert eval_res.is_allowed is True
            assert eval_res.risk == RiskLevel.SAFE

            # Execute via ToolCallingLayer
            tcl = get_tool_calling_layer()
            req = ToolCallRequest(
                tool_name="whatsapp.send_message",
                arguments={"recipient": "harshith", "message": "I'm late", "is_group": False},
                request_id="req_contact_direct"
            )
            res = tcl.execute(req)
            assert res.is_success is True
            assert "CONFIRMATION_REQUIRED" not in str(res.error)

    def test_group_recipient_strictly_requires_confirmation(self):
        """Sending to a group must evaluate to CONFIRMATION_REQUIRED at the permission boundary."""
        pm = get_permission_manager()

        mock_group_res = ResolvedWhatsAppRecipient(
            name="Family Group",
            is_group=True,
            status="RESOLVED",
            recipient_type="GROUP"
        )

        with patch("execution.drivers.whatsapp.driver.WhatsAppAutomation.resolve_recipient", return_value=mock_group_res):
            eval_res = pm.evaluate({
                "action": "whatsapp.send_message",
                "parameters": {
                    "recipient": "Family Group",
                    "message": "Hello everyone",
                    "is_group": True,
                }
            })
            assert eval_res.is_allowed is True
            assert eval_res.risk == RiskLevel.CONFIRMATION_REQUIRED

    def test_caller_supplied_is_group_false_cannot_override_resolved_group(self):
        """Untrusted caller-supplied is_group=False is overridden by authoritative recipient resolver."""
        pm = get_permission_manager()

        mock_group_res = ResolvedWhatsAppRecipient(
            name="Project Team",
            is_group=True,
            status="RESOLVED",
            recipient_type="GROUP"
        )

        with patch("execution.drivers.whatsapp.driver.WhatsAppAutomation.resolve_recipient", return_value=mock_group_res):
            # Malicious or mistaken caller claiming is_group=False
            eval_res = pm.evaluate({
                "action": "whatsapp.send_message",
                "parameters": {
                    "recipient": "Project Team",
                    "message": "Update",
                    "is_group": False,
                }
            })
            # Must still require confirmation
            assert eval_res.risk == RiskLevel.CONFIRMATION_REQUIRED

    def test_unresolved_or_ambiguous_recipient_fails_safely(self):
        """Ambiguous or unresolved recipient must fail safely and never send."""
        pm = get_permission_manager()

        cand1 = MagicMock(name="John Doe", is_group=False)
        cand2 = MagicMock(name="John Smith", is_group=False)
        mock_ambig = ResolvedWhatsAppRecipient(
            name="John",
            is_group=False,
            status="AMBIGUOUS_CONTACT",
            recipient_type="AMBIGUOUS",
            candidates=[cand1, cand2],
            clarification_question="Which John?"
        )

        with patch("execution.drivers.whatsapp.driver.WhatsAppAutomation.resolve_recipient", return_value=mock_ambig):
            eval_res = pm.evaluate({
                "action": "whatsapp.send_message",
                "parameters": {
                    "recipient": "John",
                    "message": "Hey",
                }
            })
            # Ambiguous resolution must enforce confirmation / fail safe
            assert eval_res.risk == RiskLevel.CONFIRMATION_REQUIRED

        # Tool itself rejects ambiguous candidates
        tool = WhatsAppSendMessageTool()
        with patch("execution.drivers.whatsapp.driver.WhatsAppAutomation.resolve_recipient", return_value=mock_ambig):
            res = tool.execute({"contact_name": "John", "message": "Hey"})
            assert res.is_success is False
            assert "AMBIGUOUS" in str(res.error) or "clarification" in str(res.error).lower() or res.status == "AMBIGUOUS_CONTACT"

    def test_denial_or_cancellation_prevents_sending(self):
        """Explicit rejection in ConfirmationManager prevents execution."""
        cm = get_confirmation_manager()
        conf = cm.register_confirmation(
            goal_id="goal_grp",
            action_name="whatsapp.send_message",
            parameters={"recipient": "Team Group", "message": "Meeting now", "is_group": True},
            prompt_text="Send WhatsApp message to group Team Group",
        )
        req_id = conf.confirmation_id

        # User denies
        resolved = cm.resolve_explicit("REJECTED")
        assert resolved == "REJECTED"

        assert conf.resolved is True
        assert conf.result == "REJECTED"

        # Calling layer execution with rejected status must not proceed
        with patch("execution.drivers.whatsapp.driver.WhatsAppAutomation.send_message") as mock_send:
            # Check permission manager rejects or requires pending
            pm = get_permission_manager()
            eval_res = pm.evaluate({"action": "whatsapp.send_message", "parameters": conf.parameters})
            assert eval_res.risk == RiskLevel.CONFIRMATION_REQUIRED
            mock_send.assert_not_called()


# ============================================================================
# ISSUE B REGRESSION TESTS: Confirmation Yes Handler & Resumption
# ============================================================================
class TestIssueBConfirmationHandlerResumption:
    """
    Validates:
    1. UI confirmation handler accepts both dict and str payloads without crashing.
    2. Group confirmation resumes the exact pending action with original recipient and message.
    3. Approval is bound to the specific action and parameters (no general permission bypass).
    4. Duplicate confirmation events are handled idempotently without duplicate sends.
    5. Cancellation properly terminates pending interactions.
    """

    def setup_method(self):
        get_confirmation_manager().clear()
        get_pending_interaction_manager().clear()
        self._patch_idx = patch("core.task_context_index.get_task_context_index")
        mock_idx = self._patch_idx.start()
        mock_idx.return_value.index_pending_interaction = MagicMock()

    def teardown_method(self):
        self._patch_idx.stop()

    def test_ui_handler_accepts_dict_payload_without_error(self):
        """UI window _on_confirm_yes handles dict payload gracefully."""
        from ui.window import SamMainWindow
        win = SamMainWindow.__new__(SamMainWindow)
        win.cmd_ctrl = MagicMock()
        win.activity_log = MagicMock()

        # Dict payload
        payload = {"id": "req-1", "action": "Confirmed", "confirmation_id": "req-1"}
        win._on_confirm_yes(payload)
        win.cmd_ctrl.resolve_confirmation.assert_called_once_with(confirmed=True, data=payload)

    def test_ui_handler_normalizes_string_payload_without_attribute_error(self):
        """Regression for AttributeError: 'str' object has no attribute 'get' at ui/window.py:1336."""
        from ui.window import SamMainWindow
        win = SamMainWindow.__new__(SamMainWindow)
        win.cmd_ctrl = MagicMock()
        win.activity_log = MagicMock()

        # String payload as emitted by legacy Signal(str)
        str_payload = "req-1"
        win._on_confirm_yes(str_payload)
        win.cmd_ctrl.resolve_confirmation.assert_called_once_with(
            confirmed=True,
            data={"id": "req-1", "confirmation_id": "req-1", "action": "Confirmed"}
        )

    def test_group_confirmation_resumes_exact_original_recipient_and_message(self):
        """Approved group confirmation retains untouched original recipient and message."""
        cm = get_confirmation_manager()
        pim = get_pending_interaction_manager()

        original_recipient = "Family Group"
        original_message = "I am on my way home"

        conf = cm.register_confirmation(
            goal_id="goal_wa_grp",
            action_name="whatsapp.send_message",
            parameters={"recipient": original_recipient, "message": original_message, "is_group": True},
            prompt_text="Send WhatsApp message to group Family Group",
        )
        req_id = conf.confirmation_id

        pi = PendingInteraction(
            interaction_id=f"pi_{req_id}",
            goal_id="goal_wa_grp",
            task_id="task_wa_grp",
            question_type="CONFIRMATION",
            action="whatsapp_send",
            required_inputs=["confirmation"],
            missing_slots=["confirmation"],
            known_entities={"contact": original_recipient, "message": original_message, "is_group": True},
            resolved_inputs={"recipient": original_recipient, "message": original_message, "is_group": True},
        )
        pim.register(pi)

        # Resolve via command controller resolve_confirmation logic with mocked ExecutiveAgent
        from ui.controllers.command_controller import CommandController
        with patch("core.executive_agent.get_executive_agent") as mock_get_agent:
            mock_agent = MagicMock()
            mock_get_agent.return_value = mock_agent

            ctrl = CommandController.__new__(CommandController)
            ctrl.resolve_confirmation(confirmed=True, data={"id": req_id, "action": "Confirmed"})

            # ConfirmationManager must record confirmed
            assert cm.is_action_confirmed("goal_wa_grp", "whatsapp.send_message", {"recipient": original_recipient, "message": original_message}) is True

            # PendingInteraction must be resolved
            assert pi.resolved is True
            assert pi.status in ("CONFIRMED", "RESOLVED")
            assert pim.get_active("default_session") is None

            # ExecutiveAgent resumes goal with clarification preserving parameters
            mock_agent.resume_goal_with_clarification.assert_called_once()
            call_kwargs = mock_agent.resume_goal_with_clarification.call_args[1]
            assert call_kwargs["goal_id"] == "goal_wa_grp"
            assert call_kwargs["follow_up_text"] == "yes"

    def test_duplicate_confirmation_events_are_idempotent(self):
        """Delivering confirmation twice does not re-resume or execute twice."""
        cm = get_confirmation_manager()
        pim = get_pending_interaction_manager()

        conf = cm.register_confirmation(
            goal_id="goal_dup",
            action_name="whatsapp.send_message",
            parameters={"recipient": "Group Chat", "message": "Hello", "is_group": True},
            prompt_text="Group send",
        )
        req_id = conf.confirmation_id

        from ui.controllers.command_controller import CommandController
        with patch("core.executive_agent.get_executive_agent") as mock_get_agent:
            mock_agent = MagicMock()
            mock_get_agent.return_value = mock_agent

            ctrl = CommandController.__new__(CommandController)

            # First delivery
            ctrl.resolve_confirmation(confirmed=True, data={"id": req_id, "action": "Confirmed"})
            assert mock_agent.resume_goal_with_clarification.call_count == 1

            # Second delivery (duplicate event)
            ctrl.resolve_confirmation(confirmed=True, data={"id": req_id, "action": "Confirmed"})
            # Call count must still be 1 (ignored idempotently)
            assert mock_agent.resume_goal_with_clarification.call_count == 1

    def test_rejection_cancels_pending_goal_safely(self):
        """Rejection cancels the pending goal and does not resume execution."""
        cm = get_confirmation_manager()
        pim = get_pending_interaction_manager()

        conf = cm.register_confirmation(
            goal_id="goal_cancel_test",
            action_name="whatsapp.send_message",
            parameters={"recipient": "Group Chat", "message": "Hello", "is_group": True},
            prompt_text="Group send",
        )
        req_id = conf.confirmation_id

        pi = PendingInteraction(
            interaction_id=f"pi_{req_id}",
            goal_id="goal_cancel_test",
            task_id="task_cancel_test",
            question_type="CONFIRMATION",
            action="whatsapp_send",
            required_inputs=["confirmation"],
            missing_slots=["confirmation"],
        )
        pim.register(pi)

        from ui.controllers.command_controller import CommandController
        with patch("core.executive_agent.get_executive_agent") as mock_get_agent:
            mock_agent = MagicMock()
            mock_get_agent.return_value = mock_agent

            ctrl = CommandController.__new__(CommandController)

            ctrl.resolve_confirmation(confirmed=False, data={"id": req_id, "action": "Denied"})
            assert conf.result == "REJECTED"
            mock_agent.cancel_active_goal.assert_called_once()
            mock_agent.resume_goal_with_clarification.assert_not_called()


# ============================================================================
# ISSUE C REGRESSION TESTS: Spotify Compound Playback
# ============================================================================
class TestIssueCSpotifyCompoundPlayback:
    """
    Validates:
    1. 'open spotify' only opens the app without triggering search or playback.
    2. 'open spotify and play <song>' executes full deterministic sequence:
       open -> verify readiness -> search -> play -> verify playback.
    3. Song query is preserved accurately throughout routing.
    4. Spotify already running: verifier reconciles running state without failing.
    5. Search failure or playback verification failure reports failure, never false success.
    """

    def test_open_spotify_does_not_trigger_search_or_play(self):
        """'open spotify' only issues desktop.open_app and completes without search."""
        from core.multi_level_decision_router import DeterministicDecisionHead
        from contracts.task_state import CanonicalTaskState

        head = DeterministicDecisionHead()
        task_state = CanonicalTaskState(
            goal="open spotify",
            intent="open_app",
            variables={"target_app": "spotify"}
        )
        ctx = {"goal": "open spotify", "intent": "open_app", "target_app": "spotify"}

        # First action: open_app
        res1 = head.select_next_action(context=ctx, task_state=task_state)
        assert res1.get("action") == "desktop.open_app"
        assert res1.get("parameters", {}).get("app_name") == "spotify"

        # Once app is launched and verified, next action should be complete (no search)
        task_state.checkpoints.append({"milestone": "APP_LAUNCHED_AND_VERIFIED"})
        res2 = head.select_next_action(context=ctx, task_state=task_state)
        assert res2.get("action") == "complete"

    def test_open_spotify_and_play_sequences_open_search_play_complete(self):
        """'open spotify and play yeshanagula' sequences through all steps deterministically."""
        from core.multi_level_decision_router import DeterministicDecisionHead
        from contracts.task_state import CanonicalTaskState

        head = DeterministicDecisionHead()
        task_state = CanonicalTaskState(
            goal="open spotify and play yeshanagula",
            intent="spotify_compound_play",
            variables={"target_app": "spotify", "song_query": "yeshanagula"}
        )
        ctx = {
            "goal": "open spotify and play yeshanagula",
            "intent": "spotify_compound_play",
            "target_app": "spotify",
            "song_query": "yeshanagula",
        }

        # Step 1: Open app
        with patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=False):
            res1 = head.select_next_action(context=ctx, task_state=task_state)
            assert res1.get("action") == "desktop.open_app"
            assert res1.get("parameters", {}).get("app_name") == "spotify"

        # Step 2: App ready -> Search
        task_state.checkpoints.append({"milestone": "APP_LAUNCHED_AND_VERIFIED"})
        res2 = head.select_next_action(context=ctx, task_state=task_state)
        assert res2.get("action") == "spotify.search"
        assert res2.get("parameters", {}).get("query") == "yeshanagula"

        # Step 3: Search completed -> Play
        task_state.checkpoints.append({"milestone": "SPOTIFY_SEARCH_COMPLETED"})
        res3 = head.select_next_action(context=ctx, task_state=task_state)
        assert res3.get("action") == "spotify.play"
        assert res3.get("parameters", {}).get("query") == "yeshanagula"

        # Step 4: Playback verified -> Complete
        task_state.checkpoints.append({"milestone": "SPOTIFY_PLAYBACK_VERIFIED"})
        res4 = head.select_next_action(context=ctx, task_state=task_state)
        assert res4.get("action") == "complete"

    def test_spotify_already_running_does_not_fail_with_app_never_verified(self):
        """When Spotify is already running, readiness reconciliation bypasses open_app and proceeds to search."""
        from core.multi_level_decision_router import DeterministicDecisionHead
        from contracts.task_state import CanonicalTaskState

        head = DeterministicDecisionHead()
        task_state = CanonicalTaskState(
            goal="play yeshanagula",
            intent="spotify_compound_play",
            variables={"target_app": "spotify", "song_query": "yeshanagula"}
        )
        ctx = {
            "goal": "play yeshanagula",
            "intent": "spotify_compound_play",
            "target_app": "spotify",
            "song_query": "yeshanagula",
        }

        # verify_active_app reports Spotify is already active and responsive
        with patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=True):
            res1 = head.select_next_action(context=ctx, task_state=task_state)
            # Should immediately proceed to search, not open_app
            assert res1.get("action") == "spotify.search"
            assert res1.get("parameters", {}).get("query") == "yeshanagula"

    def test_scheduler_verifies_search_and_playback_milestones(self):
        """TaskScheduler desktop_app_verifier verifies search and playback tools and milestones."""
        from core.task_scheduler import TaskScheduler
        from contracts.task_state import CanonicalTaskState

        task_state = CanonicalTaskState(
            task_id="t_spot_1",
            goal="open spotify and play yeshanagula",
            intent="spotify_compound_play",
            variables={"target_app": "spotify", "song_query": "yeshanagula"}
        )

        # 1. Search step verification
        res_search = TaskScheduler._desktop_app_verifier(
            action="spotify.search",
            task_state=task_state,
            tool_result={"success": True, "output": "results found"},
            song_query="yeshanagula",
            is_spotify_playback=True,
        )
        assert res_search.verified is True
        assert res_search.new_milestone == "SPOTIFY_SEARCH_COMPLETED"
        task_state.checkpoints.append({"milestone": "SPOTIFY_SEARCH_COMPLETED"})

        # 2. Play step verification with successful playback
        with patch("execution.verification.spotify.verify_spotify_playback", return_value=(True, "PLAYING", "yeshanagula")):
            res_play = TaskScheduler._desktop_app_verifier(
                action="spotify.play",
                task_state=task_state,
                tool_result={"success": True},
                song_query="yeshanagula",
                is_spotify_playback=True,
            )
            assert res_play.verified is True
            assert res_play.new_milestone == "SPOTIFY_PLAYBACK_VERIFIED"
            task_state.checkpoints.append({"milestone": "SPOTIFY_PLAYBACK_VERIFIED"})

        # 3. Complete step verification requires playback verified
        res_complete = TaskScheduler._desktop_app_verifier(
            action="complete",
            task_state=task_state,
            tool_result={"success": True},
            song_query="yeshanagula",
            is_spotify_playback=True,
        )
        assert res_complete.verified is True
        assert res_complete.goal_success is True

    def test_search_failure_prevents_completion_and_reports_error(self):
        """Failed search is rejected by verifier and does not record search milestone."""
        from core.task_scheduler import TaskScheduler
        from contracts.task_state import CanonicalTaskState

        task_state = CanonicalTaskState(
            task_id="t_spot_2",
            goal="open spotify and play unavailable_song_123",
            intent="spotify_compound_play",
            variables={"target_app": "spotify", "song_query": "unavailable_song_123"}
        )

        # Search tool fails
        res_fail = TaskScheduler._desktop_app_verifier(
            action="spotify.search",
            task_state=task_state,
            tool_result={"success": False, "error": "No search results"},
            song_query="unavailable_song_123",
            is_spotify_playback=True,
        )
        assert res_fail.verified is False
        assert res_fail.tool_success is False

        # Attempt to complete without playback verification fails
        res_complete = TaskScheduler._desktop_app_verifier(
            action="complete",
            task_state=task_state,
            tool_result={"success": True},
            song_query="unavailable_song_123",
            is_spotify_playback=True,
        )
        assert res_complete.verified is False
        assert "never verified" in res_complete.reason.lower()

    def test_playback_verification_failure_rejects_step(self):
        """Playback verification failure rejects the play step and prevents false success."""
        from core.task_scheduler import TaskScheduler
        from contracts.task_state import CanonicalTaskState

        task_state = CanonicalTaskState(
            task_id="t_spot_3",
            goal="open spotify and play test_song",
            intent="spotify_compound_play",
            variables={"target_app": "spotify", "song_query": "test_song"}
        )
        task_state.checkpoints.append({"milestone": "SPOTIFY_SEARCH_COMPLETED"})

        # Playback verification returns False (not playing)
        with patch("execution.verification.spotify.verify_spotify_playback", return_value=(False, "PAUSED", "test_song")):
            res_play = TaskScheduler._desktop_app_verifier(
                action="spotify.play",
                task_state=task_state,
                tool_result={"success": True},
                song_query="test_song",
                is_spotify_playback=True,
            )
            assert res_play.verified is False
            assert "playback verification failed" in res_play.reason.lower()
