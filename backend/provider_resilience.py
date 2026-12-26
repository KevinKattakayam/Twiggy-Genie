"""Bounded process-local provider circuit; no replay or provider substitution.

This circuit controls provider requests only. It neither knows nor changes commerce
state, and cannot authorize fallback after a tool invocation or unknown outcome.
"""
from dataclasses import dataclass
import threading
import time


class CircuitOpen(Exception):
    pass


@dataclass(frozen=True)
class ProviderCapabilities:
    provider: str
    model: str
    structured_tools: bool


@dataclass(frozen=True)
class Lease:
    generation: int
    probe: bool


class Circuit:
    TRANSIENT=frozenset({'timeout','connection_failure','provider_server_failure','rate_limit','rate_limit_or_quota'})

    def __init__(self, *, threshold=5, cooldown=30, clock=time.monotonic):
        if type(threshold) is not int or not 1<=threshold<=20 or not 1<=cooldown<=300:
            raise ValueError('Invalid circuit limits')
        self.threshold=threshold;self.cooldown=cooldown;self.clock=clock
        self.lock=threading.Lock();self.state='CLOSED';self.failures=0
        self.until=0;self.generation=0;self.probe=False

    def acquire(self):
        with self.lock:
            if self.state=='OPEN':
                if self.clock()<self.until:raise CircuitOpen('Provider temporarily unavailable.')
                self.state='HALF_OPEN';self.probe=False
            if self.state=='HALF_OPEN':
                if self.probe:raise CircuitOpen('Provider recovery probe already in progress.')
                self.probe=True;return Lease(self.generation,True)
            return Lease(self.generation,False)

    def success(self,lease):
        with self.lock:
            if lease.generation!=self.generation:return
            if lease.probe and self.state=='HALF_OPEN':
                self.state='CLOSED';self.probe=False;self.failures=0
            elif not lease.probe and self.state=='CLOSED':self.failures=0

    def failure(self,lease,classification,retry_after=None):
        with self.lock:
            if lease.generation!=self.generation:return
            transient=classification in self.TRANSIENT
            if lease.probe and self.state=='HALF_OPEN':
                # A non-transient response proves availability, not successful use.
                if not transient:self.state='CLOSED';self.probe=False;self.failures=0;return
                self._open(retry_after);return
            if self.state!='CLOSED' or not transient:return
            self.failures+=1
            if self.failures>=self.threshold:self._open(retry_after)

    def _open(self,retry_after):
        delay=self.cooldown
        if type(retry_after) is int and retry_after>=0:delay=max(delay,min(retry_after,300))
        self.state='OPEN';self.until=self.clock()+delay;self.probe=False;self.generation+=1

    def abandon(self,lease):
        # Cancellation or local failure must release a half-open probe without
        # asserting that the provider succeeded or failed.
        with self.lock:
            if lease.probe and lease.generation==self.generation and self.state=='HALF_OPEN':self.probe=False


class CircuitRegistry:
    """Bounded process-local circuits, keyed separately by provider and model."""
    def __init__(self,limit=32):
        if type(limit) is not int or not 1<=limit<=128:raise ValueError('Invalid registry limit')
        self.limit=limit;self.lock=threading.Lock();self.circuits={}

    def get(self,provider,model):
        if any(not isinstance(x,str) or not x.strip() or len(x)>160 for x in (provider,model)):
            raise ValueError('Invalid provider identity')
        key=(provider,model)
        with self.lock:
            if key not in self.circuits:
                if len(self.circuits)>=self.limit:raise CircuitOpen('Provider health capacity reached.')
                self.circuits[key]=Circuit()
            return self.circuits[key]


REGISTRY=CircuitRegistry()

def circuit_for(provider,model):
    return REGISTRY.get(provider,model)
