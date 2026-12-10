# serviceMate_car_rental
AI car-rental assistant for AIMLCZG521 Conversational AI Group Assignment 1.

## Run with Streamlit

Requires Python 3.9 or newer.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
streamlit run streamlit_app.py
```

The app reads vehicle data from `data/cars.json` and starts at the local URL shown in the terminal, usually `http://localhost:8501`.

The Streamlit entry point stays small: `streamlit_app.py` starts the app, `ui.py` builds the Streamlit layout, `static/streamlit.css` contains its styling, `backend/chat_service.py` handles local chat responses, and `prompts.py` stores prompt text.
