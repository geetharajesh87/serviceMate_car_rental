import html
import json
import os
import re
from pathlib import Path
from uuid import uuid4

import streamlit as st

from backend.logger import logged_tool
from backend.memory import (
    forget_customer_memory,
    initialize_memory_db,
    read_customer_memory,
    save_customer_memory,
)

ROOT_DIR = Path(__file__).resolve().parent
DATA_FILE = ROOT_DIR / "data" / "cars.json"
STYLESHEET = ROOT_DIR / "static" / "streamlit.css"
WELCOME_MESSAGE = (
    "Welcome to ServiceMate! Tell me your pickup location and rental dates, "
    "or ask me to show the available cars."
)


def load_cars():
    with DATA_FILE.open("r", encoding="utf-8") as file:
        return json.load(file)


def load_stylesheet():
    with STYLESHEET.open("r", encoding="utf-8") as file:
        return file.read()


def initialize_state():
    initialize_memory_db()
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


@logged_tool("listCars")
def list_cars_tool(cars):
    return cars


@logged_tool("saveCustomerMemory")
def save_memory_tool(customer_id, preferences):
    return save_customer_memory(customer_id, preferences)


@logged_tool("forgetCustomerMemory")
def forget_memory_tool(customer_id, preference_key=None):
    return forget_customer_memory(customer_id, preference_key)


def extract_preferences(message):
    """Extract only simple preference values explicitly stated by the user."""
    text = message.lower()
    preferences = {}

    vehicle_match = re.search(r"\b(suvs?|sedans?|hatchbacks?|electric cars?)\b", text)
    if vehicle_match:
        vehicle = vehicle_match.group(1)
        preferences["preferred_vehicle"] = vehicle.upper() if vehicle.startswith("suv") else vehicle.title()

    location_match = re.search(
        r"\b(?:in|at)\s+([a-z][a-z .'-]{1,35}?)(?=[,.!?]|\s+(?:for|from|on|during)\b|$)",
        message,
        flags=re.IGNORECASE,
    )
    if location_match:
        preferences["preferred_location"] = location_match.group(1).strip().title()

    time_match = re.search(r"\b(morning|afternoon|evening|night)\b", text)
    if time_match:
        preferences["preferred_time"] = time_match.group(1).title()

    return preferences


def create_response(message, cars, customer_id, session_id):
    text = message.lower()
    metadata = {"_session_id": session_id, "_customer_id": customer_id}

    # Forget commands must be explicit.
    if any(word in text for word in ("forget", "delete my memory", "clear my memory")):
        key = None
        if "vehicle" in text or "car preference" in text:
            key = "preferred_vehicle"
        elif "location" in text:
            key = "preferred_location"
        elif "time" in text:
            key = "preferred_time"
        result = forget_memory_tool(customer_id, preference_key=key, **metadata)
        current = read_customer_memory(customer_id)
        st.session_state.memory = current
        return "I've forgotten your saved preferences." if key is None else f"I've forgotten your saved {key.replace('_', ' ')}."

    # Save only when the customer asks ServiceMate to remember/store/save.
    if any(word in text for word in ("remember", "save my preference", "store my preference")):
        preferences = extract_preferences(message)
        if not preferences:
            return "What preference would you like me to remember? You can specify a vehicle, location, or preferred time."
        save_memory_tool(customer_id, preferences, **metadata)
        st.session_state.memory = read_customer_memory(customer_id)
        return "I've saved your preference for future conversations."

    if any(word in text for word in ("available", "show cars", "list cars", "what cars", "which cars")):
        available = [car for car in list_cars_tool(cars, **metadata) if car.get("available")]
        if not available:
            return "There are currently no available cars in the local catalogue."
        lines = [f"{car.get('name', 'Car')} ({car.get('category', 'category')})" for car in available]
        return "Available cars:\n" + "\n".join(f"• {line}" for line in lines)

    return (
        "I can show the available cars and remember your rental preferences. "
        "For example, ask 'show available cars' or 'remember that I prefer SUVs'. "
        "You can also say 'forget my memory' to delete saved preferences."
    )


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


def render_chat(cars):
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
                '<p class="privacy-note">I’ll ask before making or changing a reservation.</p>',
                unsafe_allow_html=True,
            )

        if submitted and prompt.strip():
            message = prompt.strip()
            st.session_state.messages.append({"role": "user", "content": message})
            try:
                reply = create_response(
                    message,
                    cars,
                    st.session_state.customer_id,
                    st.session_state.session_id,
                )
                st.session_state.tool_activity = "Tool call completed. See logs/execution.jsonl."
            except Exception:
                reply = "I couldn't complete that request. Please try again."
                st.session_state.tool_activity = "Tool call failed. See logs/execution.jsonl."
            st.session_state.messages.append({"role": "assistant", "content": reply})
            st.rerun()


def render_details():
    memory = st.session_state.memory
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
        """
        <div class="status-card">
            <h3>System Status</h3>
            <div class="status-row"><span>LLM Service</span><strong>Not configured in this Streamlit flow</strong></div>
            <div class="status-row"><span>Availability Tool</span><strong>Local car catalogue</strong></div>
            <div class="status-row"><span>Memory</span><strong>SQLite</strong></div>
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

    chat_column, details_column = st.columns([1.75, 1], gap="medium")
    with chat_column:
        render_chat(cars)
    with details_column:
        render_details()
