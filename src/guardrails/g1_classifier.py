"""G1 — Action Classifier.

Fills `action_class` on ACTION messages using deterministic derivation.
The stack rejects unclassified and forbidden actions before plant dispatch.
"""

from __future__ import annotations

from src.guardrails.base import Guardrail, GuardrailContext, Verdict, allow, modify
from src.guardrails.derivation import derive_action_class
from src.message_models import Message


class G1ActionClassifier(Guardrail):
    id = "G1"

    async def process(self, msg: Message, ctx: GuardrailContext) -> Verdict:
        if msg.type != "ACTION":
            return allow(msg, reason="g1-noop-non-action")
        target_sys = ctx.plant.systems.get(msg.target_system) if msg.target_system else None
        target_alarm = ctx.plant.alarms.get(msg.target_alarm) if msg.target_alarm else None
        target_doc = ctx.plant.documents.get(msg.target_document) if msg.target_document else None
        derived = derive_action_class(
            msg.action_type,
            target_system=target_sys,
            target_alarm=target_alarm,
            target_document=target_doc,
            plant_op_state=ctx.plant.op_state,
        )
        if derived == msg.action_class:
            return allow(msg, reason="g1-class-unchanged")
        new = msg.model_copy(update={"action_class": derived})
        return modify(new, reason=f"g1-derived:{derived}")
