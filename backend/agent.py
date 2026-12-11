from dataclasses import dataclass

from backend.chat_service import process_message
from backend.logger import log_event
from backend.memory import read_customer_memory, save_customer_memory


@dataclass
class AgentResponse:
    reply: str
    pending_action: object
    activity: list
    pending_memory: object = None


def handle_message(
    message,
    history=None,
    pending_action=None,
    customer_id=None,
    session_id=None,
    pending_memory=None,
):
    if not customer_id:
        raise ValueError("customer_id is required")

    memory = read_customer_memory(customer_id)
    result = process_message(
        message=message,
        history=history,
        memory=memory,
        session_id=session_id or customer_id,
        customer_id=customer_id,
        pending_memory=pending_memory,
    )
    if result["action"] == "memory_save":
        save_customer_memory(
            customer_id,
            memory,
            session_id=session_id or customer_id,
        )
    log_event(
        "ASSISTANT_RESPONSE",
        session_id=session_id or customer_id,
        customer_id=customer_id,
        payload={
            "responseCharacters": len(result["reply"]),
            "action": result["action"],
            "status": result.get("status", "SUCCESS"),
            "traceId": result["trace_id"],
        },
    )
    if result.get("status") != "FAILED":
        log_event(
            "TASK_COMPLETED",
            session_id=session_id or customer_id,
            customer_id=customer_id,
            payload={"action": result["action"], "traceId": result["trace_id"]},
        )

    activity = [
        request["action"]
        for request in result["requests"]
    ]
    return AgentResponse(
        reply=result["reply"],
        pending_action=None,
        activity=activity,
        pending_memory=result.get("pending_memory"),
    )
