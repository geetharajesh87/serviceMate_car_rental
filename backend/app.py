from datetime import datetime
from html import escape
import os

from dotenv import load_dotenv
import streamlit as st

# Load configuration before importing logger/database modules so their paths
# can read values from .env at import time.
load_dotenv()

from backend.agent import handle_message
from backend.chat_service import DATA_DIR
from backend.database import initialize_database
from backend.llm import configured_model, is_configured
from backend.memory import read_customer_memory


st.set_page_config(
    page_title="ServiceMate | Car Rental Assistant",
    page_icon="🚗",
    layout="wide",
    initial_sidebar_state="expanded",
)
initialize_database()

st.markdown(
    """
    <style>
    :root {
        font-family: "Segoe UI", Arial, sans-serif;
        color: #172b4d;
        --blue: #347fe5;
        --muted: #738198;
        --line: #e4eaf2;
    }

    .stApp,
    [data-testid="stAppViewContainer"] {
        background: #f3f6fb;
        color: #172b4d;
    }
    [data-testid="stHeader"],
    [data-testid="stToolbar"],
    footer {
        visibility: hidden;
        height: 0;
    }
    [data-testid="stMain"] > div {
        padding-top: 1.25rem;
    }
    [data-testid="stMainBlockContainer"] {
        max-width: 100%;
        padding: 1.25rem clamp(16px, 3vw, 42px) 2rem;
    }
    [data-testid="stSidebar"] {
        min-width: 220px;
        max-width: 220px;
        background: #142944;
    }
    [data-testid="stSidebar"] > div:first-child {
        background: #142944;
        padding: 24px 14px;
    }
    [data-testid="stSidebar"] [data-testid="stMarkdownContainer"] {
        color: #e7eefb;
    }
    [data-testid="stSidebar"] .brand {
        display: flex;
        align-items: center;
        gap: 10px;
        padding: 0 8px;
        color: #fff;
        font-size: 19px;
        font-weight: 700;
    }
    [data-testid="stSidebar"] .brand-icon {
        display: grid;
        width: 34px;
        height: 34px;
        place-items: center;
        border-radius: 9px;
        background: var(--blue);
    }
    [data-testid="stSidebar"] .section-label {
        margin: 38px 10px 10px;
        color: #9aacc5;
        font-size: 10px;
        letter-spacing: 1px;
        text-transform: uppercase;
    }
    [data-testid="stSidebar"] .profile {
        display: flex;
        align-items: center;
        gap: 10px;
        margin-top: 40px;
        padding: 14px 5px 0;
        border-top: 1px solid #29415f;
    }
    [data-testid="stSidebar"] .avatar {
        display: grid;
        width: 32px;
        height: 32px;
        place-items: center;
        border-radius: 50%;
        color: #fff;
        background: var(--blue);
    }
    [data-testid="stSidebar"] .profile-name {
        color: #fff;
        font-size: 12px;
        font-weight: 650;
    }
    [data-testid="stSidebar"] .profile-label {
        color: #9aacc5;
        font-size: 10px;
    }
    [data-testid="stSidebar"] button {
        width: 100%;
        min-height: 42px;
        justify-content: flex-start;
        border: 0;
        border-radius: 8px;
        color: #c0cce0;
        background: transparent;
        font-size: 13px;
    }
    [data-testid="stSidebar"] button:hover {
        color: #fff;
        background: #203d60;
    }
    [data-testid="stSidebar"] button[kind="primary"] {
        color: #fff;
        background: #285184;
    }
    .topbar {
        display: flex;
        align-items: center;
        justify-content: space-between;
        margin-bottom: 20px;
    }
    .welcome-title {
        font-size: 14px;
        font-weight: 700;
    }
    .welcome-subtitle {
        margin-top: 2px;
        color: var(--muted);
        font-size: 11px;
    }
    .model-status {
        padding: 5px 9px;
        border: 1px solid var(--line);
        border-radius: 20px;
        color: var(--muted);
        background: #fff;
        font-size: 10px;
        white-space: nowrap;
    }
    [data-testid="stVerticalBlockBorderWrapper"] {
        border-color: var(--line);
        border-radius: 12px;
        background: #fff;
    }
    .st-key-chat-panel {
        min-height: calc(100vh - 130px);
    }
    .chat-heading {
        display: flex;
        align-items: center;
        gap: 10px;
        min-height: 44px;
    }
    .chat-icon {
        display: grid;
        width: 34px;
        height: 34px;
        place-items: center;
        border-radius: 9px;
        color: var(--blue);
        background: #eaf2ff;
    }
    .chat-title {
        color: #172b4d;
        font-size: 14px;
        font-weight: 700;
    }
    .subtext {
        color: var(--muted);
        font-size: 10px;
    }
    [data-testid="stButton"] button {
        border-color: var(--line);
        border-radius: 7px;
        color: #526179;
        background: #fff;
        font-size: 10px;
    }
    [data-testid="stButton"] button:hover {
        border-color: #9bb9e7;
        color: #285184;
    }
    .empty-hint {
        padding: 25vh 8px;
        color: var(--muted);
        font-size: 12px;
        text-align: center;
    }
    .message {
        display: flex;
        align-items: flex-start;
        gap: 8px;
        max-width: 88%;
        margin: 12px 0;
    }
    .message.user {
        flex-direction: row-reverse;
        margin-left: auto;
    }
    .message-icon {
        display: grid;
        flex: 0 0 28px;
        width: 28px;
        height: 28px;
        place-items: center;
        border-radius: 50%;
        color: var(--blue);
        background: #eaf2ff;
        font-size: 10px;
        font-weight: 700;
    }
    .message.user .message-icon {
        color: #fff;
        background: #67a3f2;
    }
    .message-content {
        min-width: 0;
    }
    .bubble {
        padding: 9px 12px;
        border-radius: 4px 10px 10px;
        background: #f3f6fb;
        font-size: 12px;
        overflow-wrap: anywhere;
        white-space: pre-wrap;
    }
    .message.user .bubble {
        border-radius: 10px 4px 10px 10px;
        color: #fff;
        background: var(--blue);
    }
    .timestamp {
        margin-top: 3px;
        color: var(--muted);
        font-size: 9px;
    }
    .message.user .timestamp {
        text-align: right;
    }
    [data-testid="stForm"] {
        padding: 6px;
        border: 1px solid var(--line);
        border-radius: 9px;
    }
    [data-testid="stForm"]:focus-within {
        border-color: #9bb9e7;
    }
    [data-testid="stTextInput"] input {
        border: 0;
        font-size: 11px;
    }
    .privacy {
        margin-top: 6px;
        color: var(--muted);
        font-size: 9px;
        text-align: center;
    }
    .side-heading {
        margin: 0 0 4px;
        color: #172b4d;
        font-size: 13px;
        font-weight: 700;
    }
    .side-copy {
        margin: 0;
        color: var(--muted);
        font-size: 10px;
    }
    .info-row {
        display: flex;
        justify-content: space-between;
        gap: 10px;
        margin-top: 12px;
        color: #536179;
        font-size: 10px;
    }
    .info-row strong {
        color: #526179;
        font-weight: 600;
        text-align: right;
    }
    .log-empty {
        margin-top: 12px;
        padding: 10px;
        border: 1px solid var(--line);
        border-radius: 7px;
        color: var(--muted);
        background: #f8faff;
        font-size: 10px;
    }
    .status-row strong {
        color: #8793a5;
        font-weight: 400;
    }
    @media (max-width: 760px) {
        [data-testid="stSidebar"] {
            min-width: 190px;
            max-width: 190px;
        }
        .st-key-chat-panel {
            min-height: 65vh;
        }
    }
    </style>
    """,
    unsafe_allow_html=True,
)

if "messages" not in st.session_state:
    st.session_state.messages = []
if "tool_activity" not in st.session_state:
    st.session_state.tool_activity = "No tool activity yet."
if "customer_id" not in st.session_state:
    # Stable synthetic identity for repeat-session memory demonstrations.
    # In production, replace this with the authenticated user's ID.
    st.session_state.customer_id = os.getenv(
        "SERVICEMATE_DEMO_CUSTOMER_ID", "demo-customer-001"
    ).strip() or "demo-customer-001"
if "pending_action" not in st.session_state:
    st.session_state.pending_action = None

with st.sidebar:
    st.markdown(
        '<div class="brand"><span class="brand-icon">🚗</span><span>ServiceMate</span></div>'
        '<div class="section-label">Car rental assistant</div>',
        unsafe_allow_html=True,
    )
    if st.button("▤  Chat", key="chat_navigation", type="primary"):
        st.session_state.messages = []
        st.session_state.tool_activity = "No tool activity yet."
        st.session_state.pending_action = None
    st.markdown(
        """
        <div style="padding: 4px 11px; color:#c0cce0; font-size:13px; line-height:3">
            ▣ &nbsp; My Rentals<br>
            ♡ &nbsp; Saved Cars<br>
            ? &nbsp; Help<br>
            ◉ &nbsp; Profile
        </div>
        <div class="profile">
            <div class="avatar">C</div>
            <div><div class="profile-name">Customer</div>
            <div class="profile-label">Car rental account</div></div>
        </div>
        """,
        unsafe_allow_html=True,
    )

with st.container():
    top_left, top_right = st.columns([1, 0.5], vertical_alignment="center")
    with top_left:
        st.markdown(
            '<div class="welcome-title">Welcome back!</div>'
            '<div class="welcome-subtitle">Ask. Plan. Book. Hit the road.</div>',
            unsafe_allow_html=True,
        )
    with top_right:
        model_status = (
            f"Configured · {configured_model()}"
            if is_configured()
            else "Unavailable · not configured"
        )
        st.markdown(
            '<div style="text-align:right"><span class="model-status">'
            f"{escape(model_status)}</span></div>",
            unsafe_allow_html=True,
        )

chat_column, info_column = st.columns([1.6, 0.9], gap="medium")

with chat_column:
    with st.container(border=True, key="chat-panel"):
        title_column, clear_column = st.columns([1, 0.22], vertical_alignment="center")
        with title_column:
            st.markdown(
                '<div class="chat-heading"><span class="chat-icon">▰</span><div>'
                '<div class="chat-title">Chat with ServiceMate</div>'
                '<div class="subtext">Your AI car rental assistant</div></div></div>',
                unsafe_allow_html=True,
            )
        with clear_column:
            if st.button("Clear Chat", key="clear_chat"):
                st.session_state.messages = []
                st.session_state.tool_activity = "No tool activity yet."
                st.session_state.pending_action = None
                st.rerun()

        st.markdown("---")
        if not st.session_state.messages:
            st.markdown(
                '<div class="empty-hint">Tell me your pickup location and rental dates '
                "to get started.</div>",
                unsafe_allow_html=True,
            )
        else:
            for message in st.session_state.messages:
                role = message["role"]
                icon = "C" if role == "user" else "S"
                text = escape(message["content"]).replace("\n", "<br>")
                timestamp = escape(message["timestamp"])
                st.markdown(
                    f'<div class="message {role}"><div class="message-icon">{icon}</div>'
                    f'<div class="message-content"><div class="bubble">{text}</div>'
                    f'<div class="timestamp">{timestamp}</div></div></div>',
                    unsafe_allow_html=True,
                )

        with st.form("chat_form", clear_on_submit=True):
            input_column, send_column = st.columns([1, 0.12], vertical_alignment="center")
            with input_column:
                prompt = st.text_input(
                    "Message ServiceMate",
                    placeholder="Type your message here...",
                    label_visibility="collapsed",
                )
            with send_column:
                submitted = st.form_submit_button("➤", use_container_width=True)
        st.markdown(
            '<div class="privacy">I’ll ask before making or changing a reservation.</div>',
            unsafe_allow_html=True,
        )

        if submitted and prompt.strip():
            timestamp = datetime.now().astimezone().strftime("%I:%M %p").lstrip("0")
            history = st.session_state.messages[-10:]
            result = handle_message(
                prompt.strip(),
                history=history,
                pending_action=st.session_state.pending_action,
                customer_id=st.session_state.customer_id,
            )
            st.session_state.messages.append(
                {"role": "user", "content": prompt.strip(), "timestamp": timestamp}
            )
            st.session_state.messages.append(
                {
                    "role": "assistant",
                    "content": result.reply,
                    "timestamp": datetime.now().astimezone().strftime("%I:%M %p").lstrip("0"),
                }
            )
            st.session_state.pending_action = result.pending_action
            if result.activity:
                st.session_state.tool_activity = " · ".join(result.activity)
            st.rerun()

with info_column:
    with st.container(border=True, key="memory-panel"):
        customer_memory = read_customer_memory(st.session_state.customer_id)
        preference_labels = (
            ("preferred_vehicle", "Preferred vehicle"),
            ("preferred_location", "Preferred location"),
            ("preferred_time", "Preferred time"),
        )
        memory_rows = "".join(
            '<div class="info-row"><span>'
            + label
            + "</span><strong>"
            + escape(customer_memory.get(key, "Not set"))
            + "</strong></div>"
            for key, label in preference_labels
        )
        st.markdown('<div class="side-heading">Customer Memory</div>', unsafe_allow_html=True)
        st.markdown(
            '<p class="side-copy">'
            + (
                "No customer details have been saved."
                if not customer_memory
                else "Saved preferences for this session."
            )
            + "</p>"
            + memory_rows,
            unsafe_allow_html=True,
        )

    with st.container(border=True, key="activity-panel"):
        st.markdown('<div class="side-heading">Tool Activity Log</div>', unsafe_allow_html=True)
        st.markdown(
            f'<div class="log-empty">{escape(st.session_state.tool_activity)}</div>',
            unsafe_allow_html=True,
        )

    with st.container(border=True, key="status-panel"):
        st.markdown('<div class="side-heading">System Status</div>', unsafe_allow_html=True)
        st.markdown(
            '<div class="info-row status-row"><span>LLM Service</span>'
            f"<strong>{'Configured' if is_configured() else 'Unavailable'}</strong></div>"
            '<div class="info-row status-row"><span>Availability Tool</span>'
            '<strong>Local SQLite</strong></div>'
            '<div class="info-row status-row"><span>Booking Tool</span>'
            '<strong>Local SQLite</strong></div>'
            '<div class="info-row status-row"><span>Cancellation Tool</span>'
            '<strong>Local SQLite</strong></div>'
            '<div class="info-row status-row"><span>Memory Tool</span>'
            '<strong>Local SQLite</strong></div>',
            unsafe_allow_html=True,
        )
