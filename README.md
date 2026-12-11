# serviceMate_car_rental
AI car-rental assistant for AIMLCZG521 Conversational AI Group Assignment 1.

## Run

Requires Python 3.9 or newer.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
ollama pull gemma:2b
streamlit run streamlit_app.py
```

The Streamlit app starts at the local URL shown in the terminal, usually
`http://localhost:8501`. Ollama must be running locally. Set `OLLAMA_MODEL` to
use a different installed model, or `OLLAMA_BASE_URL` to use another Ollama
server. No API key is required and chat prompts stay on the configured Ollama
server. The sample inventory is in `data/cars.json`; availability results are
not location- or date-specific. Every chat turn uses the configured model;
tool results are passed back to the model to create customer-facing replies.
There is no rule-based reply fallback if Ollama is unavailable. Set
`SERVICEMATE_LLM_TIMEOUT_SECONDS` to change the request timeout (default 60
seconds). The model is kept loaded for 10 minutes and generated replies are
limited to 128 tokens; a correction retry may use up to 256 tokens. Inference
speed still depends on model size and hardware; `OLLAMA_MODEL` can select
another installed model.

Prompt construction removes empty context fields and keeps conversation
history within a conservative 2,600-token preflight budget. Ollama's reported
input token count remains the authoritative measurement; the estimate and
history retained/dropped counts are included in LLM call logs. See
[`docs/token_optimization_approaches.md`](docs/token_optimization_approaches.md)
for the implementation, tradeoffs, and measured comparison.

## Customer memory

The assistant stores opted-in customer preferences in the local SQLite database
`data/memory.db`, in the `CustomerMemory` table. It supports preferred vehicle
type, brand, pickup location, rental duration, and last successful booking
date. Preferences are not persisted until the customer explicitly agrees; for
example, “I usually rent SUVs” prompts for permission, and “yes” saves it.
Existing local vehicle/location preferences are migrated from the previous
database format on first initialization.

Memory remains available through the chat: customers can review saved
preferences or ask the assistant to forget them. The customer-memory panel and
its direct UI controls are not displayed; SQLite persistence and consent
handling remain enabled.

To demonstrate pickup-city memory:
1. Say, “My preferred pickup city is Bengaluru.”
2. Confirm when ServiceMate asks whether to save it.
3. Close and reopen the chat, then say, “Hi.” ServiceMate should mention the
   saved city and ask whether to use it; it will not use it without confirmation.
4. Say, “Yes, use Bengaluru. I want to book a car.” The assistant should keep
   Bengaluru for this conversation and ask for dates, not ask for the city again.

Both demo interfaces use `C001` as the customer ID. Streamlit can override it
with `SERVICEMATE_DEMO_CUSTOMER_ID`; the static chat stores `C001` in browser
local storage. Use a different ID for a separate customer profile.

Set `SERVICEMATE_MEMORY_DATABASE_PATH` before starting the app to use another
database file. The default database is local and should not be committed.

## Logging and assignment evidence

Events are appended to `logs/execution.jsonl`, one JSON object per line. Each
record includes the required `timestamp`, UUID `run_id`, UUID `session_id`,
pseudonymized `customer_id`, `event_type`, and object-valued `payload`; legacy
display fields are also retained for the case-evidence table. Customer IDs are
hashed rather than written in clear text. The latest user request is recorded
on `USER_MESSAGE` events, and the model's JSON response on `LLM_CALL` events.
These text fields are limited to 1,000 characters; email addresses and phone
numbers are redacted, while dates are retained. The assembled prompt/history is
not stored. Since model output may repeat user-provided details, treat the log
as potentially sensitive. Tool inputs are sanitized. LLM events also include
the model, token counts when provided, and latency; tool events include
sanitized results, status, latency, attempt number, and retry count.

Tool calls can use a simulated transient failure rate per attempt, configured
with `SERVICEMATE_BACKEND_FAILURE_RATE` (default `0`). They retry with a short
backoff for at most three attempts (two retries); after three consecutive
failures the tool circuit opens, the failure and customer notification are
logged, and the assistant returns a graceful message.

For reproducible fault scenarios, set
`SERVICEMATE_BACKEND_FAILURE_SCRIPT` to an ordered, comma-separated list of
stages: `before_tool` fails before a tool executes, and
`after_reservation_commit` simulates losing the response after a reservation
has committed. A stage is consumed only when its matching point is reached.
For example, set the failure rate to `0` and the script to
`before_tool,after_reservation_commit` to inject one failure at each stage.

Dashboard analytics (LLM/tool calls, tool success/failure rates, average
latency, token totals, memory events, retries, bookings, and cancellations)
are calculated from the JSONL evidence file.

The dashboard's **Recent structured log events** panel shows recent records
and can filter by event type, status, or text across the displayed fields. Use
**Download unedited JSONL evidence** to save the complete file. In the
sidebar's **Evaluation labels** panel, set the assignment Run ID, Case ID,
Variant ID, and Program version. After each response, check the expected state
and record PASS, FAIL, or BLOCKED with a state/evidence reference in **Record
case outcome**. Do not edit the raw log used as final evidence.

For a clean assignment run, set these variables before starting Streamlit:

```powershell
$env:SERVICEMATE_RUN_ID = "A1-final-run-01"
$env:SERVICEMATE_CASE_ID = "V01-01"
$env:SERVICEMATE_VARIANT_ID = "V01"
$env:SERVICEMATE_PROGRAM_VERSION = "git-commit-or-release-tag"
$env:SERVICEMATE_LOG_PATH = "logs\assignment-final.jsonl"
$env:SERVICEMATE_BACKEND_FAILURE_RATE = "0"
$env:SERVICEMATE_LLM_TIMEOUT_SECONDS = "30"
streamlit run streamlit_app.py
```

Use a new log path for final evidence rather than mixing it with earlier
development interactions. Set the failure rate to `0.2` for a statistical
reliability run, or use `SERVICEMATE_BACKEND_FAILURE_SCRIPT` for a repeatable
specific failure sequence.

## Architecture and agent lifecycle

```mermaid
flowchart TD
    User[Customer] --> Streamlit[ui.render_chat]
    User --> Browser[static/serviceMate.html]
    Browser --> Handler[app.ApplicationHandler._handle_chat]
    Streamlit -->|message, history, session| Agent[chat_service.process_message]
    Handler -->|message, history, session| Agent
    Agent --> Build[build_messages]
    Build --> LLM[llm_client.generate_json]
    LLM --> Ollama[Local Ollama model]
    Ollama --> Validate[validate_agent_response]
    Validate --> Route[_route_action]
    Route -->|availability| Tool[chat_service.check_car_availability]
    Route -->|reserve/cancel| Reservations[SQLite reservations]
    Route -->|save/read/forget| Memory[SQLite CustomerMemory]
    Reservations --> FinalReply[LLM-generated customer reply]
    Tool --> FinalReply
    FinalReply --> UI
```

The model requests booking or cancellation actions through the validated tool
contract; database tools enforce availability and reservation ownership.

## Prompt evaluation

Two prompt versions are evaluated three times against the same seven fixed
cases (21 model calls per version) to reduce run-to-run variance. The comparison
measures valid-schema rate, action accuracy, argument match rate, and mean model
latency; it writes per-case results to
`reports/prompt_comparison.json`.

```bash
python -m backend.prompt_eval
```

The report contains observed model outputs and scores, not simulated results.
Run it again after changing a prompt to compare the versions against the same
dataset and local model.
