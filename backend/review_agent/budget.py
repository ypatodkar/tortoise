"""One serial ledger per authorized review, including query embeddings."""

import math
import os
import time
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field

from backend.review_tools.source import ToolError


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    iterations: int = Field(default=10, ge=1, le=50)
    tool_calls: int = Field(default=16, ge=1, le=100)
    tokens: int = Field(default=100000, ge=1000, le=1000000)
    cost_usd: float = Field(default=0.15, gt=0, le=10)
    seconds: int = Field(default=180, ge=5, le=900)

    @classmethod
    def configured(cls):
        return cls(
            **{
                k: os.environ["TORTOISE_REVIEW_" + k.upper()]
                for k in cls.model_fields
                if "TORTOISE_REVIEW_" + k.upper() in os.environ
            }
        )


class StopReview(Exception):
    pass


class FinalTurn(StopReview):
    """Investigation must yield its remaining allowance to reporting."""


class Budget:
    def __init__(self, limits, deadline, notify):
        self.limits, self.deadline, self.notify = limits, deadline, notify
        self.input = self.output = self.held_tokens = 0
        self.cost = self.held_cost = Decimal(0)
        self.blocked = None
        self.final = False
        self.protected_tokens = 0
        self.protected_usd = Decimal(0)
        self.tools_available = None
        self.metrics = {}
        self.report_seconds = 0.0
        self.previous_context = set()

    def protect_report(self, tokens, cost):
        self.protected_tokens = tokens
        self.protected_usd = Decimal(str(cost))

    def release_report(self):
        self.final = True
        self.blocked = None
        self.protect_report(0, 0)

    def remaining_time(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise StopReview("Execution time limit reached.")
        return left

    def reserve(self, tokens, usd):
        self.remaining_time()
        cost = Decimal(str(usd))
        if (
            self.input + self.output + self.held_tokens + self.protected_tokens + tokens
            > self.limits.tokens
        ):
            self.blocked = "Review token limit reached."
        elif self.cost + self.held_cost + self.protected_usd + cost > Decimal(
            str(self.limits.cost_usd)
        ):
            self.blocked = "Review cost limit reached."
        if self.blocked:
            raise ToolError("budget_exhausted", self.blocked)
        self.held_tokens += tokens
        self.held_cost += cost
        self.notify()
        return tokens, cost

    def settle(self, reservation, inputs, outputs, usd):
        if (
            not all(type(n) is int and n >= 0 for n in (inputs, outputs))
            or not math.isfinite(usd)
            or usd < 0
        ):
            raise StopReview("Provider usage could not be verified.")
        self.held_tokens -= reservation[0]
        self.held_cost -= reservation[1]
        self.input += inputs
        self.output += outputs
        self.cost += Decimal(str(usd))
        self.notify()

    def snapshot(self):
        return dict(
            final_reserved_tokens=self.protected_tokens,
            final_reserved_usd=float(self.protected_usd),
            input_tokens=self.input,
            output_tokens=self.output,
            cost_usd=float(self.cost),
            reserved_tokens=self.held_tokens,
            reserved_usd=float(self.held_cost),
        )
