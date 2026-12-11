import html
import os
import sqlite3
from pathlib import Path
from uuid import uuid4

import streamlit as st

from backend.chat_service import get_fixture_version, process_message
from backend.database import initialize_database
from backend.llm_client import ModelUnavailableError, get_model_name, get_model_status
from backend.logger import (
    LOG_FILE,
    ToolUnavailableError,
    get_dashboard_analytics,
    logged_tool,
    log_event,
    read_recent_logs,
    register_application_lifecycle,
    sanitize_log_data,
    sanitize_log_text,
    summarize_result,
    write_case_evaluation,
    write_log,
)
from backend.memory import (
    forget_customer_memory,
    read_customer_memory,
    save_customer_memory,
)
from backend.prompts import WELCOME_MESSAGE

ROOT_DIR = Path(__file__).resolve().parent
STYLESHEET = ROOT_DIR / "static" / "streamlit.css"


def load_stylesheet():
    with STYLESHEET.open("r", encoding="utf-8") as file:
        return file.read()


def initialize_state():
    initialize_database()
    if "messages" not in st.session_state:
        st.session_state.messages = []
    if "pending_prompt" not in st.session_state:
        st.session_state.pending_prompt = None
    if "is_processing" not in st.session_state:
        st.session_state.is_processing = False
    if "customer_id" not in st.session_state:
        # Stable demo ID makes preferences available after an app restart.
        st.session_state.customer_id = (
            os.getenv("SERVICEMATE_DEMO_CUSTOMER_ID", "C001").strip()
            or "C001"
        )
    if "session_id" not in st.session_state:
        st.session_state.session_id = str(uuid4())
    if "run_id" not in st.session_state:
        st.session_state.run_id = (
            os.getenv("SERVICEMATE_RUN_ID") or st.session_state.session_id
        )
    if "case_id" not in st.session_state:
        st.session_state.case_id = os.getenv("SERVICEMATE_CASE_ID", "interactive")
    if "variant_id" not in st.session_state:
        st.session_state.variant_id = os.getenv(
            "SERVICEMATE_VARIANT_ID", "unassigned"
        )
    if "program_version" not in st.session_state:
        st.session_state.program_version = os.getenv(
            "SERVICEMATE_PROGRAM_VERSION", "working-tree"
        )
    if "tool_activity" not in st.session_state:
        st.session_state.tool_activity = "No tool activity yet."
    if "last_case_turn" not in st.session_state:
        st.session_state.last_case_turn = None
    if "last_sensitive_values" not in st.session_state:
        st.session_state.last_sensitive_values = []
    if "last_evaluated_trace_id" not in st.session_state:
        st.session_state.last_evaluated_trace_id = None
    if "pending_memory" not in st.session_state:
        st.session_state.pending_memory = None
    st.session_state.memory = read_customer_memory(st.session_state.customer_id)


@logged_tool("saveCustomerMemory")
def save_memory_tool(customer_id, preferences):
    return save_customer_memory(customer_id, preferences)


@logged_tool("forgetCustomerMemory")
def forget_memory_tool(customer_id, preference_key=None):
    return forget_customer_memory(customer_id, preference_key)


def create_response(message, history=None):
    customer_id = st.session_state.customer_id
    memory_before = dict(st.session_state.memory)
    memory = dict(memory_before)
    trace_id = str(uuid4())
    context = {
        "sessionId": st.session_state.session_id,
        "runId": st.session_state.run_id,
        "caseId": st.session_state.case_id,
        "variantId": st.session_state.variant_id,
        "programVersion": st.session_state.program_version,
        "fixtureVersion": get_fixture_version(),
        "inputReference": st.session_state.case_id,
        "traceId": trace_id,
        "model": get_model_name(),
        "promptVersion": "v2",
    }

    try:
        result = process_message(
            message=message,
            history=history,
            memory=memory,
            session_id=st.session_state.session_id,
            customer_id=customer_id,
            run_id=st.session_state.run_id,
            case_id=st.session_state.case_id,
            variant_id=st.session_state.variant_id,
            trace_id=trace_id,
            program_version=st.session_state.program_version,
            pending_memory=st.session_state.pending_memory,
        )
        st.session_state.pending_memory = result.get("pending_memory")
        tool_context = {
            "_session_id": result["session_id"],
            "_customer_id": customer_id,
            "_run_id": result["run_id"],
            "_case_id": result["case_id"],
            "_trace_id": result["trace_id"],
            "_prompt_version": result["prompt_version"],
            "_variant_id": result["variant_id"],
            "_program_version": result["program_version"],
            "_fixture_version": result["fixture_version"],
        }

        if result["action"] == "memory_save":
            save_memory_tool(customer_id, memory, **tool_context)
        elif result["action"] == "memory_forget":
            forgotten = result["tool_result"]["forgotten"]
            if forgotten == "all":
                forget_memory_tool(customer_id, **tool_context)
            else:
                for preference_key in forgotten:
                    forget_memory_tool(
                        customer_id,
                        preference_key=preference_key,
                        **tool_context,
                    )

        memory_after = read_customer_memory(customer_id)
        st.session_state.memory = memory_after
        sensitive_values = [
            message,
            *memory_before.values(),
            *memory_after.values(),
        ]
        for request in result["requests"]:
            arguments = request.get("arguments", {})
            sensitive_values.extend(
                arguments[key]
                for key in ("city", "pickup_date", "return_date")
                if isinstance(arguments.get(key), str)
            )
            preferences = arguments.get("preferences")
            if isinstance(preferences, dict):
                sensitive_values.extend(preferences.values())
        case_turn = {
            **context,
            "eventType": "CASE_TURN",
            "status": result.get("status", "SUCCESS"),
            "caseOutcome": "UNASSESSED",
            "inputCharacters": len(message),
            "actualAction": result["action"],
            "actualResponse": sanitize_log_text(
                result["reply"], sensitive_values=sensitive_values
            ),
            "observedToolCalls": sanitize_log_data(
                result["requests"], "observedToolCalls"
            ),
            "observedToolResult": summarize_result(result["tool_result"]),
            "stateBefore": {"memoryKeys": sorted(memory_before)},
            "stateAfter": {"memoryKeys": sorted(memory_after)},
            "stateChanged": memory_before != memory_after,
        }
        write_log(case_turn)
        st.session_state.last_case_turn = case_turn
        st.session_state.last_sensitive_values = sensitive_values
        st.session_state.last_evaluated_trace_id = None
        return result
    except Exception as error:
        failure_turn = {
            **context,
            "eventType": "CASE_TURN",
            "status": "FAILED",
            "caseOutcome": "UNASSESSED",
            "inputCharacters": len(message),
            "actualResponse": "No assistant response; request failed.",
            "errorType": type(error).__name__,
            "stateBefore": {"memoryKeys": sorted(memory_before)},
            "stateAfter": {"verified": False},
            "stateChanged": None,
        }
        write_log(failure_turn)
        log_event(
            "TASK_FAILED",
            session_id=st.session_state.session_id,
            customer_id=customer_id,
            payload={"stage": "dashboard_response", "errorType": type(error).__name__},
        )
        st.session_state.last_case_turn = failure_turn
        st.session_state.last_sensitive_values = [message, *memory_before.values()]
        st.session_state.last_evaluated_trace_id = None
        raise


def render_sidebar():
    with st.sidebar:
        st.markdown(
            """
            <div class="sidebar-brand">
                <div class="sidebar-logo">🚗</div>
                <span class="sidebar-brand-name">ServiceMate</span>
            </div>
            <div class="sidebar-section">Car rental assistant</div>
            <div class="nav-active"><span>💬</span><span class="nav-label">Chat</span></div>
            <div class="nav-item"><span>▦</span><span class="nav-label">My Rentals</span></div>
            <div class="nav-item"><span>♡</span><span class="nav-label">Saved Cars</span></div>
            <div class="nav-item"><span>ⓘ</span><span class="nav-label">Help</span></div>
            <div class="nav-item"><span>♙</span><span class="nav-label">Profile</span></div>
            """,
            unsafe_allow_html=True,
        )
        with st.expander("Evaluation labels"):
            st.text_input("Run ID", key="run_id")
            st.text_input("Case ID", key="case_id")
            st.text_input("Variant ID", key="variant_id")
            st.text_input("Program version", key="program_version")


def render_chat():
    with st.container(border=True):
        header_left, header_right = st.columns([5, 1])
        with header_left:
            st.markdown(
                """
                <div class="card-header" style="border:0;padding:0;">
                    <div class="chat-icon">💬</div>
                    <div>
                        <p class="card-title">Chat with ServiceMate</p>
                        <span class="card-subtitle">Your AI car rental assistant</span>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        with header_right:
            if st.button("Clear Chat", key="clear_chat"):
                st.session_state.messages = []
                st.session_state.pending_prompt = None
                st.session_state.is_processing = False
                st.session_state.tool_activity = "No tool activity yet."
                st.rerun()

        st.markdown('<div style="height:1px;background:#e4eaf2;"></div>', unsafe_allow_html=True)
        chat_body = st.container(height=500)
        with chat_body:
            if not st.session_state.messages:
                st.markdown(
                    f'<div class="empty-message">{html.escape(WELCOME_MESSAGE)}</div>',
                    unsafe_allow_html=True,
                )
            else:
                for message in st.session_state.messages:
                    role = message["role"]
                    avatar = "C" if role == "user" else "S"
                    content = html.escape(message["content"])
                    st.markdown(
                        f'<div class="chat-row {role}"><div class="chat-avatar">{avatar}</div>'
                        f'<div class="chat-bubble">{content}</div></div>',
                        unsafe_allow_html=True,
                    )
            if st.session_state.is_processing:
                st.markdown(
                    '<div class="chat-row assistant">'
                    '<div class="chat-avatar">S</div>'
                    '<div class="chat-bubble typing-indicator">'
                    "ServiceMate is thinking..."
                    "</div></div>",
                    unsafe_allow_html=True,
                )

        with st.container():
            with st.form("chat_form", clear_on_submit=True):
                input_column, send_column = st.columns([8, 1])
                with input_column:
                    prompt = st.text_input(
                        "Message",
                        placeholder="Type your message here...",
                        label_visibility="collapsed",
                    )
                with send_column:
                    submitted = st.form_submit_button(
                        "➤",
                        disabled=st.session_state.is_processing,
                    )
            st.markdown(
                '<p class="privacy-note">I can check availability, reserve a car, cancel reservations, and remember preferences.</p>',
                unsafe_allow_html=True,
            )

        if submitted and prompt.strip():
            message = prompt.strip()
            st.session_state.messages.append({"role": "user", "content": message})
            st.session_state.pending_prompt = message
            st.session_state.is_processing = True
            st.rerun()

        if st.session_state.pending_prompt is not None:
            message = st.session_state.pending_prompt
            st.session_state.pending_prompt = None
            try:
                with st.spinner("Checking that for you..."):
                    result = create_response(
                        message,
                        st.session_state.messages[:-1],
                    )
                    reply = result["reply"]
                    if result.get("status") != "FAILED":
                        log_event(
                            "TASK_COMPLETED",
                            session_id=st.session_state.session_id,
                            customer_id=st.session_state.customer_id,
                            payload={
                                "action": result["action"],
                                "traceId": result["trace_id"],
                            },
                        )
                    log_event(
                        "ASSISTANT_RESPONSE",
                        session_id=st.session_state.session_id,
                        customer_id=st.session_state.customer_id,
                        payload={
                            "responseCharacters": len(reply),
                            "action": result["action"],
                            "status": result.get("status", "SUCCESS"),
                            "traceId": result["trace_id"],
                        },
                    )
                    if result.get("status") == "FAILED":
                        st.session_state.tool_activity = (
                            "Action failed after retries; the customer was notified."
                        )
                    elif result["requests"]:
                        st.session_state.tool_activity = (
                            f"Completed action: {result['action']}."
                        )
                    else:
                        st.session_state.tool_activity = "No tool action required."
            except (
                ModelUnavailableError,
                ToolUnavailableError,
                ValueError,
                OSError,
                sqlite3.Error,
            ) as error:
                reply = f"Request failed: {error}"
                st.session_state.tool_activity = f"Request failed: {error}"
                log_event(
                    "ASSISTANT_RESPONSE",
                    session_id=st.session_state.session_id,
                    customer_id=st.session_state.customer_id,
                    payload={
                        "responseCharacters": len(reply),
                        "status": "FAILED",
                    },
                )
            finally:
                st.session_state.is_processing = False
            st.session_state.messages.append({"role": "assistant", "content": reply})
            st.rerun()


def render_details(model_status):
    llm_status = "Available" if model_status["available"] else "Unavailable"
    availability_tool_status = "Local car catalogue"
    st.markdown(
        f"""
        <div class="status-card">
            <h3>Tool Activity Log</h3>
            <div class="tool-log">{html.escape(st.session_state.tool_activity)}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    with st.expander("Record case outcome"):
        st.caption(
            "After checking the expected state, record PASS, FAIL, or BLOCKED. "
            "Use a fixture/evidence reference; do not enter private values."
        )
        outcome = st.selectbox(
            "Outcome",
            ["Select outcome", "PASS", "FAIL", "BLOCKED"],
            key="case_outcome",
        )
        state_reference = st.text_input(
            "State check / evidence reference",
            placeholder="e.g. memory key present; screenshot V01-01",
            key="state_check_reference",
        )
        last_turn = st.session_state.last_case_turn
        already_recorded = (
            last_turn is not None
            and st.session_state.last_evaluated_trace_id == last_turn["traceId"]
        )
        if st.button(
            "Record case result",
            key="record_case_result",
            disabled=last_turn is None or already_recorded,
        ):
            if outcome == "Select outcome":
                st.error("Choose PASS, FAIL, or BLOCKED.")
            elif not state_reference.strip():
                st.error("Add a concise state check or evidence reference.")
            elif last_turn["caseId"] in {"", "interactive", "unassigned"}:
                st.error("Set an assignment Case ID in the sidebar first.")
            elif last_turn["variantId"] in {"", "unassigned"}:
                st.error("Set your assigned Variant ID in the sidebar first.")
            else:
                write_case_evaluation({
                    "caseOutcome": outcome,
                    "runId": last_turn["runId"],
                    "caseId": last_turn["caseId"],
                    "variantId": last_turn["variantId"],
                    "programVersion": last_turn["programVersion"],
                    "fixtureVersion": last_turn["fixtureVersion"],
                    "sessionId": last_turn["sessionId"],
                    "traceId": last_turn["traceId"],
                    "model": last_turn["model"],
                    "promptVersion": last_turn["promptVersion"],
                    "stateAssertionRef": sanitize_log_text(
                        state_reference,
                        sensitive_values=st.session_state.last_sensitive_values,
                    ),
                    "stateBefore": last_turn["stateBefore"],
                    "stateAfter": last_turn["stateAfter"],
                    "stateChanged": last_turn["stateChanged"],
                    "logReference": last_turn["traceId"],
                })
                st.session_state.last_evaluated_trace_id = last_turn["traceId"]
                st.success(f"Recorded {outcome} for {last_turn['caseId']}.")

    with st.expander("Recent structured log events", expanded=True):
        try:
            events = read_recent_logs()
        except (OSError, ValueError) as error:
            st.error(f"Could not read the structured log: {error}")
            events = []

        if events:
            event_types = sorted({
                str(event.get("eventType") or event.get("event_type") or "UNKNOWN")
                for event in events
            })
            statuses = sorted({
                str(status)
                for event in events
                if (status := event.get("caseOutcome") or event.get("status")) is not None
            })
            filter_columns = st.columns([1, 1, 2])
            selected_event_type = filter_columns[0].selectbox(
                "Event type",
                ["All event types", *event_types],
                key="structured_log_event_filter",
            )
            selected_status = filter_columns[1].selectbox(
                "Status",
                ["All statuses", *statuses],
                key="structured_log_status_filter",
            )
            search_text = filter_columns[2].text_input(
                "Search log text",
                placeholder="Request, response, tool, trace ID...",
                key="structured_log_search",
            ).strip().casefold()

            rows = []
            for event in events:
                event_type = str(
                    event.get("eventType") or event.get("event_type") or "UNKNOWN"
                )
                status = event.get("caseOutcome") or event.get("status")
                if (
                    selected_event_type != "All event types"
                    and event_type != selected_event_type
                ):
                    continue
                if (
                    selected_status != "All statuses"
                    and str(status) != selected_status
                ):
                    continue

                usage = event.get("usage") or {}
                payload = event.get("payload")
                if not isinstance(payload, dict):
                    payload = {}
                response = event.get("response")
                if not isinstance(response, dict):
                    response = payload.get("response")
                if not isinstance(response, dict):
                    response = {}
                rows.append({
                    "Timestamp": event.get("timestamp"),
                    "Run": event.get("runId"),
                    "Case": event.get("caseId"),
                    "Variant": event.get("variantId"),
                    "Event": event.get("eventType"),
                    "Model / tool": (
                        event.get("model")
                        or event.get("toolName")
                        or event.get("stage")
                    ),
                    "Outcome": event.get("caseOutcome") or event.get("status"),
                    "Details": (
                        event.get("actualResponse")
                        or event.get("stateAssertionRef")
                        or event.get("stage")
                        or event.get("action")
                        or response.get("action")
                    ),
                    "User request": (
                        event.get("userRequest")
                        or payload.get("userRequest")
                    ),
                    "Model response": response.get("modelResponse"),
                    "Tokens (in/out)": (
                        f"{usage.get('inputTokens', '-')}/"
                        f"{usage.get('outputTokens', '-')}"
                    ),
                    "Latency ms": event.get("latencyMs"),
                    "Trace ID": event.get("traceId"),
                })
            if search_text:
                rows = [
                    row for row in rows
                    if search_text in " ".join(
                        str(value) for value in row.values() if value is not None
                    ).casefold()
                ]

            st.caption(f"Showing {len(rows)} of {len(events)} recent events.")
            if rows:
                st.dataframe(rows, hide_index=True, use_container_width=True)
            else:
                st.caption("No events match the selected filters.")
        else:
            st.caption("No structured events have been recorded yet.")

        if LOG_FILE.is_file():
            try:
                raw_log = LOG_FILE.read_bytes()
            except OSError as error:
                st.error(f"Could not prepare the raw log download: {error}")
            else:
                st.download_button(
                    "Download unedited JSONL evidence",
                    data=raw_log,
                    file_name=LOG_FILE.name,
                    mime="application/x-ndjson",
                    key="download_execution_log",
                )
        st.caption(f"Append-only evidence file: {LOG_FILE}")

    with st.expander("Assignment analytics"):
        try:
            analytics = get_dashboard_analytics()
        except (OSError, ValueError) as error:
            st.error(f"Could not calculate log analytics: {error}")
        else:
            analytics_columns = st.columns(3)
            analytics_columns[0].metric("LLM Calls", analytics["total_llm_calls"])
            analytics_columns[1].metric("Tool Calls", analytics["total_tool_calls"])
            analytics_columns[2].metric(
                "Average Response Time",
                f"{analytics['average_response_time_ms']:.0f} ms",
            )
            analytics_columns = st.columns(3)
            analytics_columns[0].metric(
                "Prompt Tokens", analytics["prompt_tokens"]
            )
            analytics_columns[1].metric(
                "Completion Tokens", analytics["completion_tokens"]
            )
            analytics_columns[2].metric(
                "Total Tokens", analytics["total_tokens"]
            )
            analytics_columns = st.columns(3)
            analytics_columns[0].metric(
                "Tool Success Rate", f"{analytics['tool_success_rate']:.0%}"
            )
            analytics_columns[1].metric(
                "Tool Failure Rate", f"{analytics['tool_failure_rate']:.0%}"
            )
            analytics_columns[2].metric("Retries", analytics["retry_count"])
            analytics_columns = st.columns(3)
            analytics_columns[0].metric(
                "Memory Events", analytics["memory_usage_count"]
            )
            analytics_columns[1].metric("Bookings", analytics["booking_count"])
            analytics_columns[2].metric(
                "Cancellations", analytics["cancellation_count"]
            )

    if st.session_state.last_case_turn:
        with st.expander("Last case details"):
            st.json({
                "Input reference": st.session_state.last_case_turn["inputReference"],
                "Actual action": st.session_state.last_case_turn.get("actualAction"),
                "Actual response (sanitized)": st.session_state.last_case_turn.get("actualResponse"),
                "Observed tool calls": st.session_state.last_case_turn.get("observedToolCalls"),
                "Observed tool result": st.session_state.last_case_turn.get("observedToolResult"),
                "State before": st.session_state.last_case_turn.get("stateBefore"),
                "State after": st.session_state.last_case_turn.get("stateAfter"),
            })

    st.markdown(
        f"""
        <div class="status-card">
            <h3>System Status</h3>
            <div class="status-row"><span>LLM Service</span><strong>{html.escape(llm_status)} · {html.escape(model_status["model"])}</strong></div>
            <div class="status-row"><span>Availability Tool</span><strong>{availability_tool_status}</strong></div>
            <div class="status-row"><span>Booking Tool</span><strong>Connected (SQLite)</strong></div>
            <div class="status-row"><span>Cancellation Tool</span><strong>Connected (SQLite)</strong></div>
            <div class="status-row"><span>Memory</span><strong>SQLite</strong></div>
            <p>{html.escape(model_status["detail"])}</p>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_app():
    initialize_state()
    register_application_lifecycle(
        st.session_state.session_id,
        st.session_state.customer_id,
    )
    st.markdown(f"<style>{load_stylesheet()}</style>", unsafe_allow_html=True)
    model_status = get_model_status()

    render_sidebar()
    st.markdown(
        '<p class="welcome-title">Welcome back!</p>'
        '<p class="welcome-subtitle">Ask. Plan. Book. Hit the road.</p>',
        unsafe_allow_html=True,
    )

    chat_column, details_column = st.columns([1.75, 1], gap="medium")
    with chat_column:
        render_chat()
    with details_column:
        render_details(model_status)
