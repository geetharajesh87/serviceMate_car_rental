from dataclasses import dataclass

from backend.chat_service import process_message
from backend.memory import read_customer_memory, save_customer_memory


@dataclass
class AgentResponse:
    reply: str
    pending_action: object
    activity: list


def handle_message(message, history=None, pending_action=None, customer_id=None):
    if not customer_id:
        raise ValueError("customer_id is required")

    memory = read_customer_memory(customer_id)
    result = process_message(
        message=message,
        history=history,
        memory=memory,
        session_id=customer_id,
        customer_id=customer_id,
    )
    save_customer_memory(customer_id, memory)

    activity = [
        request["action"]
        for request in result["requests"]
    ]
    return AgentResponse(
        reply=result["reply"],
        pending_action=None,
        activity=activity,
    )
