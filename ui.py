import html
import os
import sqlite3
from pathlib import Path
from uuid import uuid4

import streamlit as st

from backend.chat_service import process_message
from backend.database import initialize_database
from backend.llm_client import ModelUnavailableError, get_model_status
from backend.logger import logged_tool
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
    if "customer_id" not in st.session_state:
        # Stable demo ID makes preferences available after an app restart.
        st.session_state.customer_id = (
            os.getenv("SERVICEMATE_DEMO_CUSTOMER_ID", "demo-customer-001").strip()
            or "demo-customer-001"
        )
    if "session_id" not in st.session_state:
        st.session_state.session_id = str(uuid4())
    if "tool_activity" not in st.session_state:
        st.session_state.tool_activity = "No tool activity yet."
    st.session_state.memory = read_customer_memory(st.session_state.customer_id)


@logged_tool("saveCustomerMemory")
def save_memory_tool(customer_id, preferences):
    return save_customer_memory(customer_id, preferences)


@logged_tool("forgetCustomerMemory")
def forget_memory_tool(customer_id, preference_key=None):
    return forget_customer_memory(customer_id, preference_key)


def create_response(message, history=None):
    customer_id = st.session_state.customer_id
    memory = dict(st.session_state.memory)
    result = process_message(
        message=message,
        history=history,
        memory=memory,
        session_id=st.session_state.session_id,
        customer_id=customer_id,
    )

    if result["action"] == "memory_save":
        save_memory_tool(
            customer_id,
            memory,
            _session_id=st.session_state.session_id,
            _customer_id=customer_id,
        )
    elif result["action"] == "memory_forget":
        forgotten = result["tool_result"]["forgotten"]
        if forgotten == "all":
            forget_memory_tool(
                customer_id,
                _session_id=st.session_state.session_id,
                _customer_id=customer_id,
            )
        else:
            for preference_key in forgotten:
                forget_memory_tool(
                    customer_id,
                    preference_key=preference_key,
                    _session_id=st.session_state.session_id,
                    _customer_id=customer_id,
                )

    st.session_state.memory = read_customer_memory(customer_id)
    return result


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
                        f'<div class="chat-row {role}"><div class="chat-avatar">{avatar}</div>'
                        f'<div class="chat-bubble">{content}</div></div>',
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
            try:
                result = create_response(message, st.session_state.messages[:-1])
                reply = result["reply"]
                st.session_state.tool_activity = (
                    f"Completed action: {result['action']}."
                    if result["requests"]
                    else "No tool action required."
                )
            except (ModelUnavailableError, ValueError, OSError, sqlite3.Error) as error:
                reply = f"Request failed: {error}"
                st.session_state.tool_activity = f"Request failed: {error}"
            st.session_state.messages.append({"role": "assistant", "content": reply})
            st.rerun()


def render_details(model_status):
    memory = st.session_state.memory
    llm_status = "Available" if model_status["available"] else "Unavailable"
    availability_tool_status = "Local car catalogue"
    values = {
        "preferred_vehicle": "Not set",
        "preferred_location": "Not set",
        "preferred_time": "Not set",
    }
    values.update(memory)
    st.markdown(
        f"""
        <div class="status-card">
            <h3>Customer Memory</h3>
            <p>{'Saved preferences are available across app restarts.' if memory else 'No customer details have been saved.'}</p>
            <div class="memory-row"><span>Preferred vehicle</span><strong>{html.escape(values['preferred_vehicle'])}</strong></div>
            <div class="memory-row"><span>Preferred location</span><strong>{html.escape(values['preferred_location'])}</strong></div>
            <div class="memory-row"><span>Preferred time</span><strong>{html.escape(values['preferred_time'])}</strong></div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    if st.button("Forget Memory", key="forget_memory", type="secondary"):
        forget_memory_tool(
            st.session_state.customer_id,
            _session_id=st.session_state.session_id,
            _customer_id=st.session_state.customer_id,
        )
        st.session_state.memory = {}
        st.success("Saved customer preferences have been deleted.")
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
            <div class="status-row"><span>Memory</span><strong>SQLite</strong></div>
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
