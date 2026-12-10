import html
from pathlib import Path
from uuid import uuid4

import streamlit as st

from backend.chat_service import AgentOutputError, process_message
from backend.llm_client import ModelUnavailableError, get_model_status
from backend.prompts import WELCOME_MESSAGE


ROOT_DIR = Path(__file__).resolve().parent
STYLESHEET = ROOT_DIR / "static" / "streamlit.css"


def load_stylesheet():
    with STYLESHEET.open("r", encoding="utf-8") as file:
        return file.read()


def initialize_state():
    if "messages" not in st.session_state:
        st.session_state.messages = []
    if "memory" not in st.session_state:
        st.session_state.memory = {}
    if "tool_activity" not in st.session_state:
        st.session_state.tool_activity = "No tool activity yet."
    if "session_id" not in st.session_state:
        st.session_state.session_id = str(uuid4())
    if "customer_id" not in st.session_state:
        st.session_state.customer_id = str(uuid4())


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
                        f"""
                        <div class="chat-row {role}">
                            <div class="chat-avatar">{avatar}</div>
                            <div class="chat-bubble">{content}</div>
                        </div>
                        """,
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
                    submitted = st.form_submit_button("➤")

            st.markdown(
                '<p class="privacy-note">Booking and cancellation are not available in this demo.</p>',
                unsafe_allow_html=True,
            )

        if submitted and prompt.strip():
            message = prompt.strip()
            history = st.session_state.messages[-8:]
            st.session_state.messages.append({"role": "user", "content": message})
            try:
                result = process_message(
                    message,
                    history=history,
                    memory=st.session_state.memory,
                    session_id=st.session_state.session_id,
                    customer_id=st.session_state.customer_id,
                )
                st.session_state.messages.append({
                    "role": "assistant",
                    "content": result["reply"],
                })
                st.session_state.tool_activity = (
                    f"{result['action']} · {result['model']}"
                )
            except (ModelUnavailableError, AgentOutputError, ValueError) as error:
                st.session_state.messages.append({
                    "role": "assistant",
                    "content": f"I couldn't complete that request: {error}",
                })
                st.session_state.tool_activity = f"Request failed · {error}"
            st.rerun()


def render_details(model_status):
    memory = st.session_state.memory
    preferred_vehicle = html.escape(memory.get("preferred_vehicle", "Not set"))
    preferred_location = html.escape(memory.get("preferred_location", "Not set"))
    preferred_time = html.escape(memory.get("preferred_time", "Not set"))
    llm_status = "Connected" if model_status["available"] else "Unavailable"
    availability_tool_status = "Connected"
    st.markdown(
        f"""
        <div class="status-card">
            <h3>Customer Memory</h3>
            <p>Preferences saved in this session.</p>
            <div class="memory-row"><span>Preferred vehicle</span><strong>{preferred_vehicle}</strong></div>
            <div class="memory-row"><span>Preferred location</span><strong>{preferred_location}</strong></div>
            <div class="memory-row"><span>Preferred time</span><strong>{preferred_time}</strong></div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.markdown(
        f"""
        <div class="status-card">
            <h3>Tool Activity Log</h3>
            <div class="tool-log">{html.escape(st.session_state.tool_activity)}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.markdown(
        f"""
        <div class="status-card">
            <h3>System Status</h3>
            <div class="status-row"><span>LLM Service</span><strong>{html.escape(llm_status)} · {html.escape(model_status["model"])}</strong></div>
            <div class="status-row"><span>Availability Tool</span><strong>{availability_tool_status}</strong></div>
            <div class="status-row"><span>Booking Tool</span><strong>Not connected</strong></div>
            <div class="status-row"><span>Cancellation Tool</span><strong>Not connected</strong></div>
            <p>{html.escape(model_status["detail"])}</p>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_app():
    initialize_state()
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
