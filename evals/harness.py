"""Evaluation adapter contract; no organizer schema or official results assumed."""
from dataclasses import dataclass
from typing import Iterable, Protocol, Literal
import time
import math

@dataclass(frozen=True)
class Outcome:
    # None means that a particular measure cannot be determined.
    task_success: bool | None
    constraint_violation: bool | None
    tool_calls: int | None
    cost_usd: float | None
    status: Literal["success", "agent_failure", "backend_failure", "evaluator_failure", "blocked", "indeterminate"] | None = None

class EvaluationBlocked(Exception):
    pass

class BackendFailure(Exception):
    pass

class Adapter(Protocol):
    def load_intents(self, source: str) -> Iterable[object]: ...
    def run_and_judge(self, intent: object) -> Outcome: ...

def run(adapter: Adapter, source: str) -> dict:
    outcomes = []
    durations = []
    for intent in adapter.load_intents(source):
        start = time.monotonic()
        try:
            result = adapter.run_and_judge(intent)
            if not isinstance(result, Outcome):
                raise TypeError('Adapter must return Outcome')
            if any(v is not None and type(v) is not bool for v in (result.task_success, result.constraint_violation)):
                raise ValueError('Success and violation measures must be boolean or unknown')
            if (result.tool_calls is not None and (type(result.tool_calls) is not int or result.tool_calls < 0)) or (result.cost_usd is not None and (type(result.cost_usd) not in (int, float) or not math.isfinite(result.cost_usd) or result.cost_usd < 0)):
                raise ValueError('Invalid tool call or cost measurement')
            statuses = {'success', 'agent_failure', 'backend_failure', 'evaluator_failure', 'blocked', 'indeterminate'}
            if result.status is not None and result.status not in statuses:
                raise ValueError('Invalid outcome status')
            if result.status == 'success' and result.task_success is not True:
                raise ValueError('A success outcome must have a successful task measurement')
            if result.status == 'agent_failure' and result.task_success is not False:
                raise ValueError('An agent failure must have a failed task measurement')
            if result.status in {'blocked', 'evaluator_failure', 'backend_failure', 'indeterminate'} and result.task_success is not None:
                raise ValueError('Unresolved outcomes cannot claim task success or failure')
        except EvaluationBlocked:
            result = Outcome(None, None, None, None, 'blocked')
        except BackendFailure:
            result = Outcome(None, None, None, None, 'backend_failure')
        except Exception:
            # Keep details out of shared output, including intent and merchant data.
            result = Outcome(None, None, None, None, 'evaluator_failure')
        durations.append(time.monotonic() - start)
        outcomes.append(result)
    def metric(field):
        vals = [getattr(o,field) for o in outcomes if getattr(o,field) is not None]
        return {'known':len(vals),'unknown':len(outcomes)-len(vals),'average':sum(vals)/len(vals) if vals else None}
    counts = {name:0 for name in ('success', 'agent_failure', 'backend_failure', 'evaluator_failure', 'blocked', 'indeterminate')}
    for outcome in outcomes:
        status = outcome.status or ('indeterminate' if outcome.task_success is None else 'success' if outcome.task_success else 'agent_failure')
        if status not in counts:
            raise ValueError('Invalid outcome status')
        counts[status] += 1
    return {'outcomes':counts, 'intent_count':len(outcomes), 'task_success':metric('task_success'),
            'constraint_violation':metric('constraint_violation'), 'tool_calls':metric('tool_calls'),
            'latency_seconds':{'known':len(durations),'average':sum(durations)/len(durations) if durations else None},
            'cost_usd':metric('cost_usd')}
