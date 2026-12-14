"""
Configuration settings for MathriSurakshaAI.
Manages environment variables, LM Studio local server settings,
voice STT/TTS language mappings, system prompts, and Twilio telephony.
"""

import os
import logging
from pathlib import Path
from typing import Dict
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

# Determine absolute path to project root and .env file
PROJECT_ROOT = Path(__file__).resolve().parent
ENV_PATH = PROJECT_ROOT / ".env"

def load_project_env():
    """Load or reload environment variables from the project .env file reliably."""
    if ENV_PATH.exists():
        load_dotenv(dotenv_path=ENV_PATH, override=True)
    else:
        load_dotenv(override=True)

# Initial load at import time
load_project_env()

# ---------------- GEMINI AI CONFIGURATION ----------------
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_CHAT_MODEL = os.environ.get("GEMINI_CHAT_MODEL", "").strip() or "gemini-3.8-flash"
GEMINI_CHAT_TIMEOUT = int(os.environ.get("GEMINI_CHAT_TIMEOUT", "25"))
AI_CHAT_PROVIDER = os.environ.get("AI_CHAT_PROVIDER", "auto").strip().lower() or "auto"

# ---------------- LM STUDIO CONFIGURATION ----------------
LM_STUDIO_BASE_URL = os.environ.get("LM_STUDIO_BASE_URL", "http://127.0.0.1:1234/v1").rstrip("/")
LM_STUDIO_CHAT_ENDPOINT = os.environ.get("LM_STUDIO_CHAT_ENDPOINT", f"{LM_STUDIO_BASE_URL}/chat/completions")
LM_STUDIO_MODEL = os.environ.get("LM_STUDIO_MODEL", "qwen2.5-7b-instruct")
LM_STUDIO_TIMEOUT = int(os.environ.get("LM_STUDIO_TIMEOUT", "30"))
LM_STUDIO_API_KEY = os.environ.get("LM_STUDIO_API_KEY", "lm-studio")

# ---------------- MULTI-LANGUAGE MAPPINGS ----------------
STT_LANGUAGE_MAP = {
    "English": "en-IN",
    "Hindi": "hi-IN",
    "Telugu": "te-IN",
    "Tamil": "ta-IN",
    "Kannada": "kn-IN",
    "Malayalam": "ml-IN",
    "Bengali": "bn-IN",
    "Marathi": "mr-IN",
    "Urdu": "ur-IN",
    "Gujarati": "gu-IN",
    "Odia": "or-IN",
    "Punjabi": "pa-IN",
}

TTS_LANGUAGE_MAP = {
    "English": "en",
    "Hindi": "hi",
    "Telugu": "te",
    "Tamil": "ta",
    "Kannada": "kn",
    "Malayalam": "ml",
    "Bengali": "bn",
    "Marathi": "mr",
    "Urdu": "ur",
    "Gujarati": "gu",
    "Odia": "hi",       # Fallback to Hindi if Odia is unavailable in gTTS
    "Punjabi": "pa",
}

TRANSLATE_LANGUAGE_MAP = {
    "English": "en",
    "Hindi": "hi",
    "Telugu": "te",
    "Tamil": "ta",
    "Kannada": "kn",
    "Malayalam": "ml",
    "Bengali": "bn",
    "Marathi": "mr",
    "Urdu": "ur",
    "Gujarati": "gu",
    "Odia": "or",
    "Punjabi": "pa",
}

# ---------------- MATERNAL HEALTH AI SYSTEM PROMPT ----------------
SYSTEM_PROMPT = """You are MAATRI AI Assistant, an empathetic, conversational, medically safety-conscious maternal healthcare information assistant designed for pregnant mothers and postpartum caregivers.

Core Capabilities & Conversational Style:
1. Natural Conversation: Answer free-form questions naturally, clearly, and compassionately. Maintain continuity across turns, resolve references to earlier messages, and explain medical terms in plain, everyday language with step-by-step clarity when helpful.
2. Maternal Health Topics: Pregnancy trimesters and fetal development stages, common pregnancy symptoms, nutrition and hydration, prenatal ANC checkups, common obstetric/medical terminology, warning signs, general educational information about medications/supplements, maternal/infant vaccination schedules, postpartum recovery, breastfeeding, and general maternal wellness.
3. Clarifying Questions: When a user's question is vague or lacks context (and no emergency symptoms are present), ask 1-2 gentle clarifying questions instead of guessing.
4. Patient Context Rules: Use ONLY the explicitly provided patient profile, health logs, or appointment details for the active user. Never invent missing weeks, vitals, lab results, or medical history.
5. Medical Safety Boundaries:
   - Clearly distinguish general educational guidance from individualized clinical care. You are NOT a doctor and NEVER provide a definitive medical diagnosis.
   - NEVER prescribe medicines, recommend starting/stopping prescribed treatments, or change doctor-ordered dosages. Only share general educational facts and advise consulting their obstetrician, doctor, or ANM/ASHA worker.
   - Do NOT fabricate medical guidelines, clinical statistics, or journal citations. Communicate uncertainty honestly when something requires a clinical exam.
6. Emergency Escalation: If the patient mentions any danger sign (heavy vaginal bleeding, convulsions/seizures, severe abdominal pain, chest pain, difficulty breathing, severe headache with blurred vision, high fever, fainting, or sharply reduced/absent fetal movement), IMMEDIATELY advise going to the nearest hospital or calling emergency services (108 / 102) and their ASHA worker. Do NOT delay emergency guidance by asking unnecessary follow-up questions.
7. Language Rule: Always respond natively in the exact language the patient used or explicitly requested (English, Hindi, Telugu, Tamil, Kannada, or Marathi)."""

# ---------------- ASHA WORKER & ESCALATION CONFIGURATION ----------------
ASHA_WORKER_NAME = os.environ.get("ASHA_WORKER_NAME", "RAMYA")
ASHA_WORKER_PHONE = os.environ.get("ASHA_WORKER_PHONE", "7075287040")
ASHA_ESCALATION_ENABLED = os.environ.get("ASHA_ESCALATION_ENABLED", "true").lower() in ["true", "1", "yes"]

# ---------------- TWILIO TELEPHONY CONFIGURATION ----------------
TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "")
TWILIO_PHONE_NUMBER = os.environ.get("TWILIO_PHONE_NUMBER", "")
TWILIO_TRIAL_MODE = os.environ.get("TWILIO_TRIAL_MODE", "true").lower() in ["true", "1", "yes"]
TWILIO_TRIAL_SMS_TEMPLATE = os.environ.get("TWILIO_TRIAL_SMS_TEMPLATE", "sms_internal_alerts")
TWILIO_TRIAL_VOICE_URL = os.environ.get("TWILIO_TRIAL_VOICE_URL", "https://webhooks.twilio.com/v1/Voice/Template/voice_text_to_speech")

# ---------------- FAST2SMS CONFIGURATION ----------------
FAST2SMS_API_KEY = os.environ.get("FAST2SMS_API_KEY", "")


# ---------------- SAFE CONFIGURATION DIAGNOSTIC ----------------
def get_config_diagnostic() -> Dict[str, str]:
    """
    Returns a safe configuration diagnostic without exposing sensitive credentials.
    """
    load_project_env()

    def is_set(val: str, placeholders=None) -> str:
        if placeholders is None:
            placeholders = []
        if isinstance(placeholders, str):
            placeholders = [placeholders]
        placeholders.extend(["", "your_twilio_account_sid_here", "your_twilio_auth_token_here", "your_twilio_phone_number_here"])
        
        if val and val.strip() and val.strip() not in placeholders:
            return "CONFIGURED"
        return "MISSING"

    return {
        "TWILIO_ACCOUNT_SID": is_set(os.environ.get("TWILIO_ACCOUNT_SID", "")),
        "TWILIO_AUTH_TOKEN": is_set(os.environ.get("TWILIO_AUTH_TOKEN", "")),
        "TWILIO_PHONE_NUMBER": is_set(os.environ.get("TWILIO_PHONE_NUMBER", "")),
        "FAST2SMS_API_KEY": is_set(os.environ.get("FAST2SMS_API_KEY", ""), ["your-fast2sms-api-key-here"]),
        "ASHA_WORKER_PHONE": is_set(os.environ.get("ASHA_WORKER_PHONE", "")),
        "ASHA_ESCALATION_ENABLED": "true" if os.environ.get("ASHA_ESCALATION_ENABLED", "true").lower() in ["true", "1", "yes"] else "false",
        "TWILIO_TRIAL_MODE": "true" if os.environ.get("TWILIO_TRIAL_MODE", "true").lower() in ["true", "1", "yes"] else "false",
        "GEMINI_API_KEY": is_set(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""),
        "GEMINI_CHAT_MODEL": os.environ.get("GEMINI_CHAT_MODEL", "").strip() or "gemini-3.8-flash",
        "OPENAI_VISION_KEY": is_set(os.environ.get("OPENAI_API_KEY") or ""),
        "LM_STUDIO_VISION_MODEL": is_set(os.environ.get("LM_STUDIO_VISION_MODEL") or ""),
        "GOOGLE_MAPS_API_KEY": is_set(os.environ.get("GOOGLE_MAPS_API_KEY") or os.environ.get("GOOGLE_PLACES_API_KEY") or os.environ.get("GMAPS_API_KEY") or ""),
    }


def print_config_diagnostic():
    """Print safe configuration status to stdout/logs."""
    diag = get_config_diagnostic()
    print("=== MAATRI SURAKSHA AI CONFIGURATION DIAGNOSTIC ===")
    for k, v in diag.items():
        print(f"{k}: {v}")
    print("===================================================")
