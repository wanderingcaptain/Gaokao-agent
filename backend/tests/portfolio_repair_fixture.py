"""Live browser fault injection. Return one fewer record on the post-model DB read."""
from agents.runtime import MultiAgentRuntime
from main import app
from routers import multi_agent


class WithdrawnCandidateRuntime(MultiAgentRuntime):
    def __init__(self, state, **kwargs):
        super().__init__(state, **kwargs)
        query = self.query

        def on_recheck(**filters):
            result = query(**filters)
            ids = filters.get('history_candidate_ids')
            if ids and self.execution.get('portfolio_brief'):
                # Simulate a withdrawal between screening and submission. Never
                # alter real model output, the validator, or the admissions table.
                missing = self.execution.setdefault('test_withdrawn_candidate', ids[0])
                result['candidates'] = [c for c in result['candidates'] if c['candidate_id'] != missing]
            return result

        self.query = on_recheck


multi_agent.MultiAgentRuntime = WithdrawnCandidateRuntime
