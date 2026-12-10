# serviceMate_car_rental
AI car-rental assistant for AIMLCZG521 Conversational AI Group Assignment 1.

## Run

Requires Python 3.9 or newer.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
ollama pull gemma:latest
streamlit run streamlit_app.py
```

The Streamlit app starts at the local URL shown in the terminal, usually
`http://localhost:8501`. Ollama must be running locally. Set `OLLAMA_MODEL` to
use a different installed model, or `OLLAMA_BASE_URL` to use another Ollama
server. No API key is required and chat prompts stay on the configured Ollama
server. The sample inventory is in `data/cars.json`; availability results are
not location- or date-specific.

The static browser UI can also be run with:

```bash
python -m backend.app
```

Open `http://127.0.0.1:8000`. Configure the same Ollama environment variables
before starting the server.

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
    Route -->|save/read/forget| Memory[Session memory]
    Route --> UI
```

The booking and cancellation actions are explicitly unsupported and are routed
to a clarification response.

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
