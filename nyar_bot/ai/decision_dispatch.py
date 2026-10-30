"""One final decision per durable cycle, recoverable independently of QQ delivery."""
import asyncio
import logging
from datetime import datetime

from nyar_bot.ai.dsh_gateway_client import DshGatewayProtocolError, DshGatewayRequestError
from nyar_bot.core.action import Action

_log = logging.getLogger(__name__)


async def drain_decision(owner, scope, context, cycle=None) -> bool:
    state = owner.state_store.snapshot(context)
    if cycle is None:
        cycle = owner.store.claim_cycle(scope, bot_id=owner.config.dsh_bot_id, revision=state.revision,
            now=owner.clock(), interval=owner.interval,
            policy_version="group_restrained_v1" if context.is_group_chat() else "private_active_v1")
    if cycle is None:
        return False
    batch, payload = cycle.batch, cycle.payload
    if (not state.enabled or state.revision != batch.revision or not owner.decisions_apply(context)
            or payload["bot_id"] != owner.config.dsh_bot_id):
        owner.store.cancel_cycles(scope, now=owner.clock())
        return True
    epoch = owner._epochs.get(scope, 0)
    owner._batch_epochs[batch.batch_id] = epoch
    action = None
    request_id = cycle.request_id
    try:
        if cycle.read_state == "unread":
            request_id = cycle.request_id
            if request_id is None:
                request_id = await owner.gateway.submit_decision(payload)
                owner.store.bind_request(batch.batch_id, request_id)
            result = await owner.gateway.poll_decision(payload, request_id)
            current = owner.state_store.snapshot(context)
            if not current.enabled or current.revision != batch.revision or owner._epochs.get(scope, 0) != epoch:
                owner.store.cancel_cycles(scope, now=owner.clock())
                return True
            if result["status"] != "succeeded":
                owner.store.fail_cycle(batch.batch_id, now=owner.clock(), reason="gateway_" + result["status"])
                _log.warning("event=decision_cycle_failed cycle_id=%s status=%s", batch.batch_id, result["status"])
                return True
            if not owner.store.settle_read(batch.batch_id, result, now=owner.clock()):
                return True
            cycle = owner.store.get_cycle(batch.batch_id)
            _log.info("event=decision_cycle_read cycle_id=%s count=%s decision=%s prompt_version=%s policy_version=%s",
                batch.batch_id, len(batch.messages), result["decision"]["decision"],
                result["policy"]["prompt_version"], result["policy"]["policy_version"])
        if cycle.delivery_state not in {"pending", "sending"}:
            return True
        reply = cycle.result["action"]
        action = Action.reply_text(reply["text"], delivery_action_id=reply["action_id"],
                                   expires_at=datetime.fromisoformat(reply["expires_at"]))
        owner._actions[action.delivery_action_id] = batch
        tracked = owner.outbox.delivery_status(action.delivery_action_id)
        if tracked or cycle.delivery_state == "sending":
            # Already attempted, or crashed after durably claiming a send: do not resend.
            outcome = owner._delivery_outcome(action.delivery_action_id) if tracked else "uncertain"
            owner.store.finish_delivery(batch.batch_id, outcome, now=owner.clock())
            return True
        if not owner.can_send(action):
            owner.store.finish_delivery(batch.batch_id, "failed", now=owner.clock())
            return True
        if owner.clock() >= batch.deadline_at:
            await owner.record_delivery(action, status="expired", error_code="action_expired",
                                        error_message="Decision reply expired before delivery")
            owner.store.finish_delivery(batch.batch_id, "expired", now=owner.clock())
            return True
        if owner.store.begin_delivery(batch.batch_id, now=owner.clock()):
            try:
                await owner.send_actions(owner.api, batch.context, [action])
            finally:
                current_cycle = owner.store.get_cycle(batch.batch_id)
                if current_cycle.delivery_state == "sending":
                    outcome = owner._delivery_outcome(action.delivery_action_id)
                    owner.store.finish_delivery(batch.batch_id, outcome, now=owner.clock())
        return True
    except asyncio.CancelledError:
        # Shutdown retains the bound request; off/reset separately cancel its local cycle.
        if request_id and owner._epochs.get(scope, 0) != epoch:
            try:
                await asyncio.shield(owner.gateway.cancel_request(request_id))
            except Exception:
                _log.warning("event=decision_cancel_unconfirmed cycle_id=%s", batch.batch_id)
        raise
    except (DshGatewayProtocolError, DshGatewayRequestError) as error:
        if isinstance(error, DshGatewayRequestError) and error.retryable:
            owner._defer(scope, error)
        else:
            owner.store.fail_cycle(batch.batch_id, now=owner.clock(), reason=type(error).__name__)
        return False
    except Exception as error:
        # A failed local write or network response is repaired by querying the same request.
        owner._defer(scope, error)
        return False
    finally:
        if action:
            owner._actions.pop(action.delivery_action_id, None)
            owner._delivery_results.pop(action.delivery_action_id, None)
        owner._batch_epochs.pop(batch.batch_id, None)
        owner.store.refresh(scope, now=owner.clock(), interval=owner.interval)
