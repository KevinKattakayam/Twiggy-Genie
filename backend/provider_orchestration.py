"""Provider-call orchestration with explicit, mutation-aware fallback gates.

Fallback requires explicit configuration and is blocked after a tool dispatch
unless a committed result was authoritatively reconciled. The surrounding
workflow enforces its own limits. This module grants no commerce authority.
"""
import asyncio
from dataclasses import dataclass
from enum import Enum
import time
from typing import Awaitable, Callable, FrozenSet


class ExecutionState(Enum):
    PRE_MUTATION='PRE_MUTATION'
    READ_ONLY='READ_ONLY'
    CONFIRMED_COMMITTED='CONFIRMED_COMMITTED'
    CONFIRMED_NOT_COMMITTED='CONFIRMED_NOT_COMMITTED'
    UNKNOWN_MUTATION_OUTCOME='UNKNOWN_MUTATION_OUTCOME'


class Exhausted(Exception):pass
class Incompatible(Exception):pass


@dataclass(frozen=True)
class Adapter:
    provider: str
    model: str
    capabilities: FrozenSet[str]
    call: Callable[[],Awaitable]


@dataclass
class Budget:
    deadline: float
    remaining_attempts: int
    per_attempt_seconds: float
    clock: Callable[[],float]=time.monotonic
    remaining_tools: int=4

    @classmethod
    def start(cls, *, seconds=40, attempts=5, per_attempt_seconds=20, clock=time.monotonic):
        if not 0<seconds<=300 or type(attempts) is not int or not 1<=attempts<=10 or not 0<per_attempt_seconds<=120:
            raise ValueError('Invalid provider request budget')
        return cls(clock()+seconds,attempts,per_attempt_seconds,clock)

    def admit_tools(self,count):
        """Admission only; never cancel an in-flight consequential tool."""
        if type(count) is not int or count<0:raise ValueError('Invalid tool count')
        if self.clock()>=self.deadline or count>self.remaining_tools:
            raise Exhausted('Provider workflow tool admission budget exhausted')
        self.remaining_tools-=count


async def choose(adapters, required, state, budget, *, tool_dispatched=False, reconciled_committed=False, fallback_errors=frozenset()):
    """Try compatible configured providers under the supplied safety gates.

    Returns (provider, model, result). The caller owns authoritative mutation
    reconciliation. Unknown/committed outcomes never permit fallback here.
    """
    if not adapters:raise Incompatible('No provider configured')
    last=None;compatible=False
    for index,adapter in enumerate(adapters):
        if not required.issubset(adapter.capabilities):continue
        compatible=True
        if index and (tool_dispatched or state not in (ExecutionState.READ_ONLY,ExecutionState.PRE_MUTATION)):
            if not (reconciled_committed and state==ExecutionState.CONFIRMED_COMMITTED):break
        remaining=budget.deadline-budget.clock()
        if budget.remaining_attempts<=0 or remaining<=0:raise Exhausted('Provider request budget exhausted')
        budget.remaining_attempts-=1
        from backend import workflow_context
        execution=workflow_context.CURRENT.get()
        if execution is not None:execution.begin_attempt(adapter.provider,adapter.model)
        started=time.monotonic_ns();outcome='interrupted'
        try:
            from backend import runtime_observability
            with runtime_observability.provider_span(adapter.provider):
                value=await asyncio.wait_for(adapter.call(),timeout=min(remaining,budget.per_attempt_seconds))
            if execution is not None:execution.attempt_transition('DISPATCH_POSSIBLE','RESPONSE_RECEIVED')
            outcome='success'
            return adapter.provider,adapter.model,value
        except asyncio.TimeoutError as error:
            outcome='timeout'
            if execution is not None:execution.attempt_transition('DISPATCH_POSSIBLE','USAGE_UNKNOWN')
            last=error;classification='timeout'
        except Exception as error:
            outcome='failure'
            if execution is not None:
                usage=getattr(error,'reported_usage',None)
                if (getattr(error,'classification',None)=='malformed_response'
                        and isinstance(usage,dict)
                        and all(type(usage.get(key)) is int and usage[key]>=0
                                for key in ('prompt_tokens','completion_tokens'))):
                    execution.attempt_transition('DISPATCH_POSSIBLE','RESPONSE_RECEIVED')
                    execution.record_usage(usage,'prompt_tokens','completion_tokens')
                elif execution.journal_attempt is not None:
                    execution.attempt_transition('DISPATCH_POSSIBLE','USAGE_UNKNOWN')
            last=error;classification=getattr(error,'classification',None)
        except BaseException:
            if execution is not None:execution.attempt_transition('DISPATCH_POSSIBLE','USAGE_UNKNOWN')
            raise
        finally:
            try:
                from backend import runtime_observability
                runtime_observability.observe('provider',adapter.provider,outcome,time.monotonic_ns()-started)
            except Exception:pass
        if execution is not None and execution.journal_started and classification!='circuit_open':
            # Once dispatch may have happened, do not automatically make a
            # second provider request. An operator-visible retry is separate.
            raise last
        if classification not in fallback_errors:raise last
    if last is not None:raise last
    if not compatible:raise Incompatible('No compatible provider')
    raise Exhausted('Unsafe provider fallback blocked')
