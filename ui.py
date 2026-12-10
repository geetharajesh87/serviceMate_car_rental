import html
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import streamlit as st

from backend.chat_service import create_response
from prompts import WELCOME_MESSAGE


ROOT_DIR = Path(__file__).resolve().parent
STYLESHEET = ROOT_DIR / "static" / "streamlit.css"


def load_cars():
    with DATA_FILE.open("r", encoding="utf-8") as file:
        return json.load(file)


def load_stylesheet():
    with STYLESHEET.open("r", encoding="utf-8") as file:
        return file.read()


def initialize_state():
    initialize_database()

    if "messages" not in st.session_state:
        st.session_state.messages = []
    if "memory" not in st.session_state:
        st.session_state.memory = {
            "preferred_vehicle": "Not set",
            "preferred_location": "Not set",
            "preferred_time": "Not set",
        }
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

        st.text_input("Customer ID", key="customer_id")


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

        st.markdown(
            '<div style="height:1px;background:#e4eaf2;"></div>',
            unsafe_allow_html=True
        )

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
            st.session_state.messages.append({"role": "user", "content": message})
            reply = create_response(message, cars, st.session_state.memory)
            st.session_state.messages.append({"role": "assistant", "content": reply})
            st.session_state.tool_activity = "Local availability check completed."
            st.rerun()


def render_details(model_status):
    memory = st.session_state.memory
    st.markdown(
        """
        <div class="status-card">
            <h3>Customer Memory</h3>
            <p>No customer details have been saved.</p>
            <div class="memory-row"><span>Preferred vehicle</span><strong>{html.escape(memory["preferred_vehicle"])}</strong></div>
            <div class="memory-row"><span>Preferred location</span><strong>{html.escape(memory["preferred_location"])}</strong></div>
            <div class="memory-row"><span>Preferred time</span><strong>{html.escape(memory["preferred_time"])}</strong></div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    fields = {
        "preferred_vehicle": "Preferred vehicle",
        "preferred_location": "Preferred location",
        "preferred_time": "Preferred time",
    }

    for key, label in fields.items():
        col1, col2 = st.columns([3, 1])

        with col1:
            st.write(f"**{label}:** {memory[key]}")

        with col2:
            if memory[key] != "Not set":
                if st.button("Forget", key=f"forget_{key}"):
                    forget_memory(customer_id, key)
                    st.session_state.memory[key] = "Not set"
                    st.rerun()

    if st.button("Forget All Memory", key="forget_all"):
        forget_memory(customer_id)
        st.session_state.memory = DEFAULT_MEMORY.copy()
        st.rerun()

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
    cars = load_cars()

    render_sidebar()

    st.markdown(
        '<p class="welcome-title">Welcome back!</p>'
        '<p class="welcome-subtitle">Ask. Plan. Book. Hit the road.</p>',
        unsafe_allow_html=True,
    )

    chat_column, details_column = st.columns(
        [1.75, 1],
        gap="medium"
    )

    with chat_column:
        render_chat(cars)
    with details_column:
        render_details(model_status)
