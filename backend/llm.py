from backend.llm_client import get_model_name, get_model_status


def configured_model():
    return get_model_name()


def is_configured():
    return get_model_status()["available"]
