from pathlib import Path
p=Path('core/orchestrator.py')
s=p.read_text(encoding='utf-8')
a=s.index('    def plan_task_graph(\n')
b=s.index('    def execute_task_graph(',a)
s=s[:a]+'''    def plan_task_graph(self, command, session_id="default_session", request_id=None):
        from core.planner.planner import Planner
        from core.planner.validator import PlanValidator
        from core.session.context import SessionContext, TurnContext
        registry = self.get_scheduler().tool_calling_layer.registry
        validator = PlanValidator(tool_registry=registry)
        planner = Planner(tool_registry=registry, validator=validator, planner_agent=self._planner_agent)
        proposal = planner.plan(SessionContext(session_id=session_id),
                                TurnContext(turn_id=request_id or uuid.uuid4().hex, session_id=session_id), command)
        return validator.validate(proposal)

'''+s[b:]
p.write_text(s,encoding='utf-8')
