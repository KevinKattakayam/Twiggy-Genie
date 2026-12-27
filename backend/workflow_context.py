"""Bounded chat execution context; no checkout authorization.

The context scopes one streamed chat in one process and can record provider
attempts in the primary-database journal. It is not durable conversation
continuation, authoritative reconciliation, or proof of mutation noncommit.
"""
from contextvars import ContextVar
from dataclasses import dataclass,field
import secrets
import os
import json
import time
from backend import provider_orchestration

CURRENT=ContextVar('workflow_execution_context',default=None)
READ_ONLY=frozenset({'view_cart','search_restaurants','get_menu','track_order'})


@dataclass
class Workflow:
    workflow_id: str
    owner_id: int
    started: float
    provider_budget: provider_orchestration.Budget
    remaining_mcp_calls: int
    recovery_binding: dict | None=None
    observed_token_limit: int | None=None
    estimated_token_limit: int | None=None
    estimate_bytes_per_token: int=3
    reserved_output_tokens: int=1024
    pre_dispatch_reservations: int=0
    usage_input: int=0
    usage_output: int=0
    usage_missing: bool=False
    mutation_state: str='PRE_MUTATION'
    completed_tools: list=field(default_factory=list)
    last_operation_id: str | None=None
    journal_path: str | None=None
    journal_session: str | None=None
    journal_started: bool=False
    journal_attempt: str | None=None
    estimated_input: int=0
    attempt_limit: int=5
    tool_limit: int=32
    journal_tool: str | None=None
    worker_id: str | None=None
    lease_fence: int | None=None

    def lease_identity(self):
        if self.worker_id is None or self.lease_fence is None:return None
        from hashlib import sha256
        return (sha256(self.worker_id.encode()).hexdigest(),self.lease_fence)

    @classmethod
    def start(cls,owner_id,*,seconds=None,attempts=None,per_attempt_seconds=None,mcp_calls=None,observed_token_limit=None,estimated_token_limit=None,estimate_bytes_per_token=None,reserved_output_tokens=None,clock=time.monotonic,recovery_binding=None):
        def configured(value,name,default,max_digits=3):
            if value is not None:return value
            raw=os.environ.get(name)
            if raw is None:return default
            if not raw.isascii() or not raw.isdecimal() or len(raw)>max_digits:raise ValueError('Invalid workflow limits')
            return int(raw)
        seconds=configured(seconds,'TWIGGY_WORKFLOW_SECONDS',120)
        attempts=configured(attempts,'TWIGGY_WORKFLOW_PROVIDER_ATTEMPTS',5)
        per_attempt_seconds=configured(per_attempt_seconds,'TWIGGY_WORKFLOW_PROVIDER_SECONDS',20)
        mcp_calls=configured(mcp_calls,'TWIGGY_WORKFLOW_MCP_CALLS',32)
        if observed_token_limit is None:
            raw=os.environ.get('TWIGGY_WORKFLOW_OBSERVED_TOKEN_LIMIT')
            if raw is not None:
                if not raw.isascii() or not raw.isdecimal() or len(raw)>8:raise ValueError('Invalid observed token limit')
                observed_token_limit=int(raw)
        if observed_token_limit is not None and (type(observed_token_limit) is not int or not 1<=observed_token_limit<=10000000):
            raise ValueError('Invalid observed token limit')
        if estimated_token_limit is None:
            raw=os.environ.get('TWIGGY_WORKFLOW_ESTIMATED_TOKEN_LIMIT')
            if raw is not None:
                if not raw.isascii() or not raw.isdecimal() or len(raw)>8:raise ValueError('Invalid estimated token limit')
                estimated_token_limit=int(raw)
        if estimated_token_limit is not None and (type(estimated_token_limit) is not int or not 1<=estimated_token_limit<=10000000):
            raise ValueError('Invalid estimated token limit')
        estimate_bytes_per_token=configured(estimate_bytes_per_token,'TWIGGY_WORKFLOW_ESTIMATE_BYTES_PER_TOKEN',3)
        reserved_output_tokens=configured(reserved_output_tokens,'TWIGGY_WORKFLOW_RESERVED_OUTPUT_TOKENS',1024,max_digits=4)
        if type(estimate_bytes_per_token) is not int or not 1<=estimate_bytes_per_token<=16 or type(reserved_output_tokens) is not int or not 1<=reserved_output_tokens<=1024:
            raise ValueError('Invalid provider token reservation')
        if type(owner_id) is not int or owner_id<1 or type(mcp_calls) is not int or not 1<=mcp_calls<=100:
            raise ValueError('Invalid workflow limits')
        now=clock();budget=provider_orchestration.Budget.start(seconds=seconds,attempts=attempts,
                                                               per_attempt_seconds=per_attempt_seconds,clock=clock)
        return cls(secrets.token_urlsafe(18),owner_id,now,budget,mcp_calls,recovery_binding=recovery_binding,observed_token_limit=observed_token_limit,attempt_limit=attempts,
                   estimated_token_limit=estimated_token_limit,estimate_bytes_per_token=estimate_bytes_per_token,reserved_output_tokens=reserved_output_tokens,tool_limit=mcp_calls)

    def provider_output_limit(self, provider_max):
        if type(provider_max) is not int or provider_max<1:raise ValueError('Invalid provider output limit')
        return min(provider_max,self.reserved_output_tokens)

    def admit_provider_request(self,payload,provider_max):
        """Apply an optional heuristic before dispatch; never store the payload.

        UTF-8 byte division is an estimate, not a tokenizer or a billing cap.
        """
        self.check_observed_token_limit()
        try: size=len(json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode('utf-8'))
        except (TypeError,ValueError,OverflowError):raise provider_orchestration.Exhausted('Cannot estimate provider request') from None
        estimate=(size+self.estimate_bytes_per_token-1)//self.estimate_bytes_per_token
        self.estimated_input=estimate
        if self.estimated_token_limit is None:return
        if self.usage_missing:raise provider_orchestration.Exhausted('Prior provider usage unavailable')
        projected=self.usage_input+self.usage_output+estimate+self.provider_output_limit(provider_max)
        if projected>self.estimated_token_limit:
            from backend import diagnostics
            diagnostics.emit({'event':'workflow_token_admission','status':'estimate_limit'})
            raise provider_orchestration.Exhausted('Estimated provider token budget exhausted')
        self.pre_dispatch_reservations+=1

    def ensure_journal(self):
        """Publish an owner-scoped cancellation target before work is admitted."""
        if self.journal_path is None:return False
        from backend import durable_provider_attempts as journal
        try:
            if not self.journal_started:
                remaining=max(0,self.provider_budget.deadline-self.provider_budget.clock())
                journal.create(self.journal_path,self.workflow_id,self.owner_id,self.journal_session,
                               self.recovery_binding,time.time()+remaining,self.attempt_limit,self.estimated_token_limit)
                self.journal_started=True
                from backend import workflow_lease
                self.worker_id=secrets.token_urlsafe(24)
                self.lease_fence=workflow_lease.acquire(self.journal_path,self.workflow_id,self.owner_id,self.journal_session,
                                                       self.recovery_binding,self.worker_id,seconds=120)
            else:
                from backend import workflow_lease
                workflow_lease.renew(self.journal_path,self.workflow_id,self.owner_id,self.recovery_binding,self.worker_id,self.lease_fence,seconds=120)
            return True
        except Exception as error:
            raise provider_orchestration.Exhausted('Durable workflow admission unavailable') from error

    def begin_attempt(self,provider,model):
        """Persist before dispatch; lack of a journal prevents network dispatch."""
        if self.journal_path is None:return
        from backend import durable_provider_attempts as journal
        try:
            self.ensure_journal()
            self.journal_attempt=journal.reserve(self.journal_path,self.workflow_id,self.owner_id,self.journal_session,self.recovery_binding,
                                                  provider,model,self.estimated_input,self.provider_output_limit(1000 if provider=='openai' else 1024),lease=self.lease_identity())
        except Exception as error:
            raise provider_orchestration.Exhausted('Durable provider admission unavailable') from error

    def attempt_transition(self,old,new,usage=None):
        if self.journal_attempt is None:return
        from backend import durable_provider_attempts as journal
        try:
            journal.transition(self.journal_path,self.workflow_id,self.owner_id,self.journal_session,self.recovery_binding,self.journal_attempt,old,new,usage,lease=self.lease_identity())
        except Exception as error:
            raise provider_orchestration.Exhausted('Durable provider accounting unavailable') from error
        if new in ('REPORTED','USAGE_UNKNOWN'):self.journal_attempt=None

    def finish_journal(self):
        if not self.journal_started:return
        from backend import durable_provider_attempts as journal
        journal.finish(self.journal_path,self.workflow_id,self.owner_id,self.journal_session,self.recovery_binding,lease=self.lease_identity())

    def admit_tool(self,name):
        self.check_observed_token_limit()
        if self.provider_budget.clock()>=self.provider_budget.deadline or self.remaining_mcp_calls<=0:
            raise provider_orchestration.Exhausted('Workflow tool admission exhausted')
        if self.mutation_state=='UNKNOWN_MUTATION_OUTCOME' and name not in READ_ONLY:
            raise provider_orchestration.Exhausted('Mutation outcome requires reconciliation')
        if self.journal_started:
            from backend import durable_provider_attempts as journal
            try:
                from backend import workflow_lease
                workflow_lease.renew(self.journal_path,self.workflow_id,self.owner_id,self.recovery_binding,self.worker_id,self.lease_fence,seconds=120)
                self.journal_tool=journal.admit_tool(self.journal_path,self.workflow_id,self.owner_id,self.journal_session,
                                                      self.recovery_binding,name,self.tool_limit,lease=self.lease_identity())
            except Exception as error:
                raise provider_orchestration.Exhausted('Durable tool admission unavailable or cancelled') from error
        self.remaining_mcp_calls-=1
        if name not in READ_ONLY:self.mutation_state='UNKNOWN_MUTATION_OUTCOME'
        return max(0.001,self.provider_budget.deadline-self.provider_budget.clock())

    def finish_tool(self,name,result):
        # An OK tool response is an observed result, not a reusable durable
        # idempotency key. A non-OK response does not prove noncommitment.
        status=result.get('status') if isinstance(result,dict) else None
        if self.journal_tool is not None:
            from backend import durable_provider_attempts as journal
            try:
                journal.observe_tool(self.journal_path,self.workflow_id,self.owner_id,self.journal_session,
                                     self.recovery_binding,self.journal_tool,status,lease=self.lease_identity())
            except Exception as error:
                raise provider_orchestration.Exhausted('Tool outcome could not be durably recorded; check current state') from error
            self.journal_tool=None
        self.completed_tools.append((name,status))
        if name not in READ_ONLY and status=='OK':self.mutation_state='CONFIRMED_COMMITTED'
        elif name in READ_ONLY and self.mutation_state=='PRE_MUTATION':self.mutation_state='READ_ONLY'

    def record_usage(self,usage,input_key,output_key):
        values=[usage.get(input_key),usage.get(output_key)] if isinstance(usage,dict) else [None,None]
        if any(type(v) is not int or v<0 for v in values):
            self.usage_missing=True
            self.attempt_transition('RESPONSE_RECEIVED','USAGE_UNKNOWN')
            return
        self.attempt_transition('RESPONSE_RECEIVED','REPORTED',tuple(values))
        self.usage_input+=values[0];self.usage_output+=values[1]

    def check_observed_token_limit(self):
        """Stop subsequent work on unknown or exhausted reported usage, if configured.

        This is not a pre-call reservation or a hard cap on provider billing.
        """
        if ((self.observed_token_limit is not None or self.estimated_token_limit is not None) and self.usage_missing or
            self.observed_token_limit is not None and self.usage_input+self.usage_output>=self.observed_token_limit or
            self.estimated_token_limit is not None and self.usage_input+self.usage_output>=self.estimated_token_limit):
            from backend import diagnostics
            diagnostics.emit({'event':'workflow_token_admission','status':('usage_unavailable' if self.usage_missing else 'limit_reached')})
            raise provider_orchestration.Exhausted('Observed provider token limit reached or usage unavailable')
