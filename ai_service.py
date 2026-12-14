"""
Conversational Maternal Health AI Service for Maatri Suraksha AI.

Orchestrates:
1. Primary Cloud Provider: Gemini API (default `gemini-3.8-flash`, read from GEMINI_CHAT_MODEL)
2. Optional Local Provider: LM Studio (`LMStudioClient`)
3. Offline Educational Maternal Health Fallback + Clarification Logic
4. Zero-Delay Multilingual Emergency Safety Interceptor
5. Controlled Multi-Turn Conversation Memory & Patient Context Scoping
6. Voice Interaction Turn Helper (STT -> AI -> TTS, extensible to future Gemini Live API)

Strict Medical Safety:
- Never diagnoses, prescribes medicines, adjusts dosages, or advises stopping treatment.
- Distinguishes general educational information from individualized clinical care.
- Never logs patient prompts, names, or private clinical records.
"""

import json
import os
import re
from typing import Any, Dict, List, Optional

from mtranslate import translate

from config import SYSTEM_PROMPT, TRANSLATE_LANGUAGE_MAP
from gemini_client import (
    GeminiAPIError,
    GeminiAuthError,
    GeminiChatClient,
    GeminiError,
    GeminiRateLimitError,
    GeminiTimeoutError,
)
from lm_studio_client import LMStudioClient, LMStudioError


_CACHE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dynamic_translation_cache.json")

_OFFLINE_PHRASE_TRANSLATIONS = {
    "Hindi": {
        "Calcium is essential for your baby's developing bones.": "आपके शिशु की विकसित हो रही हड्डियों के लिए कैल्शियम आवश्यक है।",
        "⚠ **CRITICAL ALERT:** These symptoms may indicate an urgent high-risk condition. Please contact your ASHA worker, ANM, or nearest emergency health center (Dial 108) immediately. Do not wait—seek immediate medical assessment.": "⚠ **गंभीर चेतावनी:** ये लक्षण तत्काल उच्च जोखिम वाली स्थिति का संकेत हो सकते हैं। कृपया तुरंत अपनी आशा कार्यकर्ता, एएनएम या नजदीकी आपातकालीन स्वास्थ्य केंद्र (108 डायल करें) से संपर्क करें। प्रतीक्षा न करें—तुरंत चिकित्सा जांच कराएं।",
    },
    "Telugu": {
        "Calcium is essential for your baby's developing bones.": "మీ శిశువు ఎముకల అభివృద్ధికి కాల్షియం చాలా అవసరం.",
        "⚠ **CRITICAL ALERT:** These symptoms may indicate an urgent high-risk condition. Please contact your ASHA worker, ANM, or nearest emergency health center (Dial 108) immediately. Do not wait—seek immediate medical assessment.": "⚠ **అత్యవసర హెచ్చరిక:** ఈ లక్షణాలు అత్యవసర హై-రిస్క్ పరిస్థితిని సూచించవచ్చు. దయచేసి వెంటనే మీ ఆశా వర్కర్, ANM లేదా సమీప అత్యవసర ఆరోగ్య కేంద్రాన్ని (108కు కాల్ చేయండి) సంప్రదించండి. ఆలస్యం చేయవద్దు—వెంటనే వైద్య పరీక్ష చేయించుకోండి.",
    },
    "Tamil": {
        "Calcium is essential for your baby's developing bones.": "உங்கள் குழந்தையின் வளரும் எலும்புகளுக்கு கால்சியம் மிகவும் அவசியம்.",
        "⚠ **CRITICAL ALERT:** These symptoms may indicate an urgent high-risk condition. Please contact your ASHA worker, ANM, or nearest emergency health center (Dial 108) immediately. Do not wait—seek immediate medical assessment.": "⚠ **அவசர எச்சரிக்கை:** இந்த அறிகுறிகள் அவசர மருத்துவ நிலையைக் குறிக்கலாம். உடனடியாக உங்கள் ஆஷா பணியாளர், ANM அல்லது அருகிலுள்ள அவசர மருத்துவ மையத்தை (108) தொடர்பு கொள்ளவும். தாமதிக்காமல் உடனே மருத்துவ ஆலோசனை பெறுங்கள்.",
    },
    "Kannada": {
        "Calcium is essential for your baby's developing bones.": "ನಿಮ್ಮ ಮಗುವಿನ ಬೆಳೆಯುತ್ತಿರುವ ಮೂಳೆಗಳಿಗೆ ಕ್ಯಾಲ್ಸಿಯಂ ಅತ್ಯಗತ್ಯ.",
        "⚠ **CRITICAL ALERT:** These symptoms may indicate an urgent high-risk condition. Please contact your ASHA worker, ANM, or nearest emergency health center (Dial 108) immediately. Do not wait—seek immediate medical assessment.": "⚠ **ತುರ್ತು ಎಚ್ಚರಿಕೆ:** ಈ ಲಕ್ಷಣಗಳು ತುರ್ತು ಅಪಾಯದ ಸ್ಥಿತಿಯನ್ನು ಸೂಚಿಸಬಹುದು. ದಯವಿಟ್ಟು ತಕ್ಷಣ ನಿಮ್ಮ ಆಶಾ ಕಾರ್ಯಕರ್ತೆ, ಎಎನ್‌ಎಂ ಅಥವಾ ಹತ್ತಿರದ ತುರ್ತು ಆರೋಗ್ಯ ಕೇಂದ್ರವನ್ನು (108ಕ್ಕೆ ಕರೆ ಮಾಡಿ) ಸಂಪರ್ಕಿಸಿ. ತಡಮಾಡದೆ ತಕ್ಷಣ ವೈದ್ಯಕೀಯ ತಪಾಸಣೆ ಮಾಡಿಸಿ.",
    },
    "Marathi": {
        "Calcium is essential for your baby's developing bones.": "तुमच्या बाळाच्या वाढणाऱ्या हाडांसाठी कॅल्शियम अत्यंत आवश्यक आहे.",
        "⚠ **CRITICAL ALERT:** These symptoms may indicate an urgent high-risk condition. Please contact your ASHA worker, ANM, or nearest emergency health center (Dial 108) immediately. Do not wait—seek immediate medical assessment.": "⚠ **तातडीची सूचना:** ही लक्षणे तातडीच्या धोक्याची स्थिती दर्शवू शकतात. कृपया ताबडतोब तुमच्या आशा कार्यकर्ती, ANM किंवा जवळच्या आपत्कालीन आरोग्य केंद्राशी (108 वर कॉल करा) संपर्क साधा. वेळ न घालवता तातडीने वैद्यकीय तपासणी करून घ्या.",
    },
}

_LANGUAGE_REQUEST_PATTERNS = {
    "English": re.compile(r"\b(?:in|to)\s+english\b", re.I),
    "Hindi": re.compile(r"\b(?:in|to)\s+hindi\b|हिंदी\s*में", re.I),
    "Telugu": re.compile(r"\b(?:in|to)\s+telugu\b|తెలుగులో", re.I),
    "Tamil": re.compile(r"\b(?:in|to)\s+tamil\b|தமிழில்", re.I),
    "Kannada": re.compile(r"\b(?:in|to)\s+kannada\b|ಕನ್ನಡದಲ್ಲಿ", re.I),
    "Marathi": re.compile(r"\b(?:in|to)\s+marathi\b|मराठीत", re.I),
}

_MARATHI_MARKERS = ("काय", "आहे", "नाही", "मला", "गरोदर", "माझ्या", "डॉक्टर", "तुम्ही", "दुखते")

SUPPORTED_CHAT_LANGUAGES = ("English", "Hindi", "Telugu", "Tamil", "Kannada", "Marathi")


class AIService:
    """Unified conversational maternal health AI service."""

    # Emergency safety keywords requiring zero-delay urgent escalation
    EMERGENCY_KEYWORDS = [
        "heart attack", "cardiac arrest", "chest pain", "pain in heart",
        "bleeding", "heavy bleeding", "vaginal bleeding", "blood",
        "dizzy", "dizziness", "faint", "fainting",
        "high swelling", "sudden swelling", "severe pain",
        "cannot breathe", "can't breathe", "difficulty breathing", "trouble breathing",
        "shortness of breath", "breathlessness", "breathing problem",
        "convulsion", "convulsions", "seizure", "seizures", "fits", "unconscious",
        "stroke", "severe headache", "blurred vision",
        "reduced fetal movement", "no fetal movement", "baby stopped moving",
        "high fever", "severe abdominal pain", "severe stomach pain", "water broke",
    ]

    MULTILINGUAL_EMERGENCY_KEYWORDS = [
        # Telugu
        "రక్తస్రావం", "రక్తం", "ఛాతీ నొప్పి", "గుండె నొప్పి", "గుండెపోటు",
        "ఊపిరి ఆడటం లేదు", "శ్వాస తీసుకోవడం కష్టం", "మూర్ఛ", "కదలిక లేదు", "కదలికలు తగ్గాయి", "తీవ్రమైన కడుపు నొప్పి",
        # Hindi & Marathi (Devanagari)
        "रक्तस्राव", "खून", "सीने में दर्द", "दिल का दौरा", "सांस लेने में तकलीफ", "सांस नहीं",
        "दौरे", "बेहोश", "तेज पेट दर्द", "रक्तस्त्राव", "छातीत दुखणे", "श्वास घेण्यास त्रास", "तीव्र पोटदुखी",
        # Tamil
        "ரத்தப்போக்கு", "நெஞ்சு வலி", "மூச்சு திணறல்", "வலிப்பு", "கடுமையான வயிற்று வலி",
        # Kannada
        "ರಕ್ತಸ್ರಾವ", "ಎದೆ ನೋವು", "ಉಸಿರಾಟದ ತೊಂದರೆ", "ಮೂರ್ಛೆ", "ತೀವ್ರ ಹೊಟ್ಟೆ ನೋವು",
    ]

    def __init__(
        self,
        client: Optional[LMStudioClient] = None,
        gemini_client: Optional[GeminiChatClient] = None,
        provider: Optional[str] = None,
    ):
        # Preserve backwards compatibility when callers construct AIService(client=lm_client)
        # specifically to test or drive LM Studio directly without explicit Gemini override.
        self._legacy_lm_mode = client is not None and gemini_client is None and provider is None
        self.client = client or LMStudioClient()
        self.gemini_client = gemini_client if gemini_client is not None else GeminiChatClient()
        self.provider_preference = (provider or ("lm_studio" if self._legacy_lm_mode else "auto")).strip().lower()

    def detect_language(self, text: str, default_lang: str = "English") -> str:
        """
        Detect target response language from explicit language requests, Unicode scripts,
        or fall back to active UI language preference.
        """
        if not text:
            return default_lang or "English"

        for lang_name, pat in _LANGUAGE_REQUEST_PATTERNS.items():
            if pat.search(text):
                return lang_name

        for char in text:
            code = ord(char)
            if 0x0C00 <= code <= 0x0C7F:
                return "Telugu"
            elif 0x0B80 <= code <= 0x0BFF:
                return "Tamil"
            elif 0x0C80 <= code <= 0x0CFF:
                return "Kannada"
            elif 0x0D00 <= code <= 0x0D7F:
                return "Malayalam"
            elif 0x0900 <= code <= 0x097F:
                if default_lang == "Marathi" or any(w in text for w in _MARATHI_MARKERS):
                    return "Marathi"
                return "Hindi"
            elif 0x0980 <= code <= 0x09FF:
                return "Bengali"
            elif 0x0A80 <= code <= 0x0AFF:
                return "Gujarati"
            elif 0x0A00 <= code <= 0x0A7F:
                return "Punjabi"
            elif 0x0B00 <= code <= 0x0B7F:
                return "Odia"
            elif 0x0600 <= code <= 0x06FF:
                return "Urdu"
        return default_lang or "English"

    def check_emergency(self, prompt: str) -> bool:
        """Check if user prompt contains life-critical emergency symptoms across languages."""
        if not prompt:
            return False
        prompt_lower = prompt.lower()
        if any(kw in prompt_lower for kw in self.EMERGENCY_KEYWORDS):
            return True
        if any(kw in prompt for kw in self.MULTILINGUAL_EMERGENCY_KEYWORDS):
            return True

        has_non_ascii = any(ord(char) > 127 for char in prompt)
        if has_non_ascii:
            try:
                translated = translate(prompt, "en", "auto").lower()
                if any(kw in translated for kw in self.EMERGENCY_KEYWORDS):
                    return True
            except Exception:
                pass
        return False

    def _trim_chat_history(
        self,
        chat_history: Optional[List[Dict[str, Any]]],
        max_messages: int = 12,
        max_chars: int = 8000,
    ) -> List[Dict[str, str]]:
        """
        Keep only recent valid user/assistant turns within bounded message & character limits
        so context stays relevant without unbounded token growth.
        """
        if not chat_history:
            return []

        cleaned: List[Dict[str, str]] = []
        for msg in chat_history:
            role = (msg.get("role") or "").strip().lower()
            content = (msg.get("content") or "").strip()
            if role in {"user", "assistant"} and content:
                cleaned.append({"role": role, "content": content})

        trimmed = cleaned[-max_messages:]
        total_chars = sum(len(m["content"]) for m in trimmed)
        while len(trimmed) > 2 and total_chars > max_chars:
            dropped = trimmed.pop(0)
            total_chars -= len(dropped["content"])
        return trimmed

    def _build_patient_context_prompt(self, user_context: Dict[str, Any]) -> str:
        """
        Assemble explicit, non-fabricated patient context block strictly for the active user.
        Returns empty string if user has not consented or no patient context is present.
        """
        if user_context.get("consent_granted") is False:
            return ""

        fields: List[str] = []
        if user_context.get("mother_name"):
            fields.append(f"Preferred Name: {user_context['mother_name']}")
        if user_context.get("pregnancy_week"):
            fields.append(f"Pregnancy Week: Week {user_context['pregnancy_week']}")
        if user_context.get("trimester"):
            fields.append(f"Trimester: {user_context['trimester']}")
        risk = user_context.get("risk_level")
        if risk and risk != "Normal":
            fields.append(f"Latest Assessed Risk Level: {risk}")
        if user_context.get("reported_symptoms"):
            syms = user_context["reported_symptoms"]
            sym_txt = ", ".join(syms) if isinstance(syms, list) else str(syms)
            if sym_txt.strip():
                fields.append(f"Recently Reported Symptoms: {sym_txt.strip()}")
        if user_context.get("upcoming_appointment"):
            fields.append(f"Upcoming Appointment: {user_context['upcoming_appointment']}")
        if user_context.get("active_medications"):
            fields.append(f"Verified Prescription List (for reference only, never alter doses): {user_context['active_medications']}")

        if not fields:
            return ""
        return (
            "Explicit Active Patient Context (use carefully for personalization; NEVER invent missing details "
            "or reference any other patient):\n- " + "\n- ".join(fields)
        )

    def get_fallback_response(self, prompt: str, chat_history: Optional[List[Dict[str, Any]]] = None) -> str:
        """
        Educational maternal health knowledge base & clarification fallback when cloud/local
        AI models are offline or unavailable. Never prescribes or provides a definitive diagnosis.
        """
        prompt_lower = (prompt or "").lower().strip()
        disclaimer = (
            "\n\n_General educational guidance only — this does not replace an examination by your doctor, ANM, or ASHA worker._"
        )

        # Handle unclear / underspecified prompts with polite clarification rather than guessing
        words = re.findall(r"[a-zA-Z]+", prompt_lower)
        vague_terms = {"help", "hi", "hello", "hey", "symptom", "symptoms", "medicine", "tablet", "pain", "issue", "problem", "doubt", "question"}
        if len(words) <= 2 and (not words or all(w in vague_terms for w in words)):
            return (
                "I would be glad to help! Could you share a little more detail so I give you accurate educational information?\n"
                "- Which **pregnancy week or trimester** (or postpartum week) are you asking about?\n"
                "- What **specific symptom, checkup, food, or question** do you have?\n\n"
                "_(If you are having heavy bleeding, severe pain, fever, blurred vision, or trouble breathing, please go to the hospital or dial **108** immediately.)_"
            )

        if any(kw in prompt_lower for kw in ["trimester", "stage", "week", "fetal development", "first trimester", "second trimester", "third trimester"]):
            return (
                "**Pregnancy Stages Overview (General Guidance):**\n"
                "- **1st Trimester (Weeks 1–12):** Early organ development; common symptoms include nausea and fatigue. Folic acid and first ANC registration are key.\n"
                "- **2nd Trimester (Weeks 13–28):** Baby grows rapidly and movements typically start around weeks 18–22; anatomy scan and Td vaccination checks take place.\n"
                "- **3rd Trimester (Weeks 29–40):** Baby gains weight and prepares for birth; monitor fetal movements daily and keep your delivery plan ready."
                + disclaimer
            )
        if any(kw in prompt_lower for kw in ["checkup", "antenatal", "ultrasound", "scan"]) or re.search(r"\b(?:anc|lab\s+test|blood\s+test)\b", prompt_lower):
            return (
                "**Prenatal Checkups (ANC):** Regular antenatal visits check blood pressure, hemoglobin (Hb), blood sugar, urine protein, baby's growth, and fetal heartbeat. "
                "Your ASHA worker or ANM can guide you on your exact MCP card visit dates."
                + disclaimer
            )
        if any(kw in prompt_lower for kw in ["breastfeed", "lactation", "milk supply", "latch", "colostrum"]):
            return (
                "**Breastfeeding Basics:** Start breastfeeding within the first hour after delivery if possible—first yellowish milk (colostrum) builds strong immunity. "
                "Feed on demand, keep baby well-latched, and stay well-hydrated. Contact a lactation counselor or pediatrician if feeding feels painful or baby has fewer wet diapers."
                + disclaimer
            )
        if any(kw in prompt_lower for kw in ["postpartum", "after delivery", "c-section recovery", "loch", "delivery recovery"]):
            return (
                "**Postpartum Care:** After birth, prioritize rest, iron- and protein-rich meals, hydration, gentle hygiene, and postnatal checkups. "
                "Seek prompt medical attention if you develop foul-smelling discharge, fever, heavy bleeding, worsening wound pain, or persistent sadness/anxiety."
                + disclaimer
            )
        if any(kw in prompt_lower for kw in ["medicine", "medication", "tablet", "dose", "dosage", "antibiotic", "paracetamol", "stop taking"]):
            return (
                "**Medication Safety:** Every medicine during pregnancy or breastfeeding should be confirmed by your prescribing doctor. "
                "I cannot prescribe medicines, adjust dosages, or advise stopping any prescribed treatment—please check with your doctor or PHC before making changes."
                + disclaimer
            )
        if any(kw in prompt_lower for kw in ["iron", "anemia", "weak", "hemoglobin"]) or re.search(r"\bhb\b", prompt_lower):
            return "To support iron intake naturally, include spinach, jaggery, lentils, and Vitamin C foods (lemon/amla) alongside any doctor-prescribed iron supplements (IFA). Do not alter supplement doses without asking your doctor." + disclaimer
        if any(kw in prompt_lower for kw in ["calcium", "milk", "bones", "paneer"]):
            return "Calcium supports your baby's developing bones and teeth. Include milk, curd/yogurt, paneer, ragi, and sesame seeds. Generally doctors advise separating calcium and iron supplements so both absorb well." + disclaimer
        if any(kw in prompt_lower for kw in ["folic", "folate", "spinach"]):
            return "Folic acid/folate supports early brain and spinal tube development. Green leafy vegetables, beans, and citrus fruits provide folate alongside any doctor-recommended prenatal supplement." + disclaimer
        if "papaya" in prompt_lower:
            return "Avoid unripe or semi-ripe papaya during pregnancy as its natural latex may irritate the uterus. Ask your doctor if you have questions about specific seasonal fruits." + disclaimer
        if "pineapple" in prompt_lower:
            return "Moderating unripe pineapple is often advised in early pregnancy if it triggers acidity or discomfort; ask your obstetrician about portion safety for your stage." + disclaimer
        if any(kw in prompt_lower for kw in ["coffee", "tea", "caffeine"]):
            return "Limiting caffeine (tea/coffee) during pregnancy is generally recommended; many guidelines suggest keeping total caffeine modest and prioritizing water, milk, or fresh buttermilk." + disclaimer
        if any(kw in prompt_lower for kw in ["water", "drink", "thirsty", "hydration"]):
            return "Aim for clean, safe drinking water regularly throughout the day (commonly 8–10 glasses unless your doctor advises fluid restriction). Good hydration supports amniotic fluid and reduces UTI risk." + disclaimer
        if any(kw in prompt_lower for kw in ["weight", "gain", "heavy"]):
            return "Healthy weight gain varies by your pre-pregnancy BMI and trimester. Your doctor or ANM tracks steady weight progress across ANC visits." + disclaimer
        if any(kw in prompt_lower for kw in ["eat", "diet", "food", "nutrition", "hungry"]):
            return "Aim for varied daily meals covering protein (dal, eggs, sprouts), iron (greens, legumes), calcium (curd, milk, ragi), fiber, and safe fluids." + disclaimer
        if any(kw in prompt_lower for kw in ["walk", "exercise", "yoga", "workout"]):
            return "Gentle movement like light walking or prenatal stretching can support circulation when your pregnancy is uncomplicated—check with your doctor before starting or continuing exercise if you have high BP, placenta issues, or pain." + disclaimer
        if any(kw in prompt_lower for kw in ["sleep", "tired", "rest", "fatigue"]):
            return "Adequate sleep and daytime rest help maternal recovery; sleeping on your left side in later trimesters often supports blood flow to the placenta." + disclaimer
        if any(kw in prompt_lower for kw in ["swell", "feet", "legs"]):
            return "Mild ankle swelling late in the day can be common; resting with feet elevated helps. However, sudden or worsening swelling in the hands, face, or around the eyes needs urgent blood pressure evaluation." + disclaimer
        if any(kw in prompt_lower for kw in ["vomit", "nausea", "morning sickness"]):
            return "Mild nausea is common in early pregnancy—small frequent meals and dry snacks can help. If vomiting prevents keeping fluids down (dehydration), seek clinic evaluation promptly." + disclaimer
        if any(kw in prompt_lower for kw in ["headache", "spin"]):
            return "Rest and hydrate for mild tension headaches, but a severe or persistent headache—especially with blurred vision or swelling—requires urgent blood pressure check at a clinic." + disclaimer
        if any(kw in prompt_lower for kw in ["back", "backache"]):
            return "Gentle posture support, supportive flat footwear, and side-lying pillows can ease mild pregnancy back discomfort. Seek care if pain radiates severely or accompanies fever or urinary burning." + disclaimer
        if any(kw in prompt_lower for kw in ["pain", "ache", "cramp"]):
            return "Mild stretching discomfort can occur as ligaments grow, while sharp, rhythmic, chest, or severe abdominal pain needs immediate medical assessment rather than home care." + disclaimer
        if any(kw in prompt_lower for kw in ["baby", "kick", "movement"]):
            return "Babies usually develop noticeable movement patterns between 18 and 24 weeks. If you notice a sudden decrease or absence of movements later in pregnancy, contact your hospital immediately." + disclaimer
        if any(kw in prompt_lower for kw in ["vaccine", "injection", "immunization"]) or re.search(r"\b(?:tt|td)\b", prompt_lower):
            return "Antenatal vaccines such as Td (Tetanus-Diphtheria) and any clinician-recommended maternal/infant immunizations are scheduled on your MCP card to protect mother and newborn." + disclaimer
        if any(kw in prompt_lower for kw in ["danger", "warning"]):
            return "Seek immediate medical care for: heavy vaginal bleeding, severe abdominal pain, convulsions/seizures, difficulty breathing, chest pain, severe headache with blurred vision, high fever, fluid leakage, or reduced baby movements." + disclaimer

        return (
            "I am your MAATRI AI Maternal Health Assistant. You can ask naturally about pregnancy stages, symptoms, nutrition, "
            "ANC checkups, warning signs, general medication safety, vaccinations, postpartum recovery, or breastfeeding. "
            "Could you tell me a bit more about what you would like to know?" + disclaimer
        )

    def translate_text(self, text: str, language_name: str) -> str:
        """Translate text from English to user's selected language using cache, mtranslate, and offline fallbacks."""
        if not text or not language_name or language_name.lower() == "english":
            return text

        target_code = TRANSLATE_LANGUAGE_MAP.get(language_name, "en")
        if target_code == "en":
            return text

        cache_data = {}
        if os.path.exists(_CACHE_PATH):
            try:
                with open(_CACHE_PATH, "r", encoding="utf-8") as f:
                    cache_data = json.load(f)
                cached = cache_data.get(language_name, {}).get(text)
                if cached:
                    return cached
            except Exception:
                cache_data = {}

        try:
            translated = translate(text, target_code, "en")
            if translated and translated.strip() and translated.strip() != text.strip():
                try:
                    cache_data.setdefault(language_name, {})[text] = translated
                    with open(_CACHE_PATH, "w", encoding="utf-8") as f:
                        json.dump(cache_data, f, ensure_ascii=False, indent=2)
                except Exception:
                    pass
                return translated
        except Exception:
            pass

        offline_lang = _OFFLINE_PHRASE_TRANSLATIONS.get(language_name, {})
        if text in offline_lang:
            return offline_lang[text]
        for eng_phrase, loc_phrase in offline_lang.items():
            if eng_phrase in text:
                return text.replace(eng_phrase, loc_phrase)

        return text

    def _has_target_script(self, text: str, target_lang: str) -> bool:
        if target_lang == "English":
            return True
        for char in text:
            code = ord(char)
            if target_lang == "Telugu" and 0x0C00 <= code <= 0x0C7F:
                return True
            if target_lang == "Tamil" and 0x0B80 <= code <= 0x0BFF:
                return True
            if target_lang in {"Hindi", "Marathi"} and 0x0900 <= code <= 0x097F:
                return True
            if target_lang == "Kannada" and 0x0C80 <= code <= 0x0CFF:
                return True
            if target_lang == "Malayalam" and 0x0D00 <= code <= 0x0D7F:
                return True
            if target_lang == "Bengali" and 0x0980 <= code <= 0x09FF:
                return True
            if target_lang == "Gujarati" and 0x0A80 <= code <= 0x0AFF:
                return True
            if target_lang == "Punjabi" and 0x0A00 <= code <= 0x0A7F:
                return True
            if target_lang == "Odia" and 0x0B00 <= code <= 0x0B7F:
                return True
            if target_lang == "Urdu" and 0x0600 <= code <= 0x06FF:
                return True
        return False

    def get_provider_status(self, provider_preference: Optional[str] = None) -> Dict[str, Any]:
        """Inspect readiness of Gemini Cloud AI and optional LM Studio Local provider safely."""
        pref = (provider_preference or self.provider_preference or "auto").strip().lower()
        gem_status = self.gemini_client.check_connection()
        lm_status = self.client.check_connection(timeout=1.0)
        return {
            "preference": pref,
            "gemini_online": bool(gem_status.get("online")),
            "gemini_model": gem_status.get("model"),
            "gemini_message": gem_status.get("message"),
            "lm_studio_online": bool(lm_status.get("online")),
            "lm_studio_model": lm_status.get("active_model"),
            "lm_studio_message": lm_status.get("message"),
        }

    def process_message(
        self,
        prompt: str,
        chat_history: Optional[List[Dict[str, Any]]] = None,
        user_context: Optional[Dict[str, Any]] = None,
        language_name: str = "English",
        custom_model: Optional[str] = None,
        provider_preference: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Unified conversational pipeline for typed and voice-transcribed patient queries.

        Returns:
            dict: {
                "response": str,
                "is_emergency": bool,
                "source": "emergency_override" | "gemini" | "lm_studio" | "fallback",
                "model": Optional[str],
                "server_online": bool,
                "detected_language": str,
                "diagnostic": Optional[str],
                "error_notice": Optional[str],
            }
        """
        user_context = user_context or {}
        risk_level = user_context.get("risk_level", "Normal")
        target_lang = self.detect_language(prompt, default_lang=language_name)
        pref = (provider_preference or self.provider_preference or "auto").strip().lower()

        # ---------------- 1. ZERO-DELAY EMERGENCY SAFETY OVERRIDE ----------------
        if self.check_emergency(prompt):
            emergency_text = (
                "⚠ **CRITICAL ALERT:** These symptoms may indicate an urgent high-risk condition. "
                "Please contact your ASHA worker, ANM, or nearest emergency health center (Dial 108) immediately. "
                "Do not wait—seek immediate medical assessment."
            )
            translated_response = self.translate_text(emergency_text, target_lang)
            return {
                "response": translated_response,
                "is_emergency": True,
                "source": "emergency_override",
                "model": None,
                "server_online": False,
                "detected_language": target_lang,
                "diagnostic": "Emergency keyword triggered immediate safety escalation.",
                "error_notice": None,
            }

        trimmed_history = self._trim_chat_history(chat_history)
        lang_instruction = (
            f"The user is communicating in {target_lang}. Respond naturally and clearly in {target_lang}. "
            "Preserve technical medical concepts in simple everyday terms."
        )
        patient_ctx_prompt = self._build_patient_context_prompt(user_context)
        full_system_prompt = "\n\n".join(
            part for part in (SYSTEM_PROMPT, lang_instruction, patient_ctx_prompt) if part
        )

        conversation_turns = trimmed_history + [{"role": "user", "content": prompt.strip()}]

        response_text = ""
        source = "fallback"
        model_used: Optional[str] = None
        server_online = False
        diagnostic = None
        error_notice: Optional[str] = None

        # ---------------- 2. PRIMARY CLOUD AI (GEMINI) ----------------
        try_gemini = pref in {"auto", "gemini"} and not self._legacy_lm_mode
        if try_gemini:
            gem_check = self.gemini_client.check_connection()
            if gem_check.get("online"):
                try:
                    response_text = self.gemini_client.create_chat_completion(
                        messages=conversation_turns,
                        system_instruction=full_system_prompt,
                    )
                    source = "gemini"
                    model_used = gem_check.get("model")
                    server_online = True
                    diagnostic = f"Generated by Gemini API ({model_used})"
                except (GeminiAuthError, GeminiRateLimitError, GeminiTimeoutError, GeminiAPIError, GeminiError) as exc:
                    error_notice = str(exc)
                    diagnostic = f"Gemini error: {exc}"
            else:
                error_notice = gem_check.get("message")
                diagnostic = error_notice

        # ---------------- 3. OPTIONAL LOCAL AI (LM STUDIO) ----------------
        if not response_text and pref in {"auto", "lm_studio"}:
            lm_status = self.client.check_connection(timeout=2.0)
            if lm_status.get("online"):
                lm_messages = [{"role": "system", "content": full_system_prompt}] + conversation_turns
                try:
                    response_text = self.client.create_chat_completion(
                        messages=lm_messages,
                        model=custom_model,
                        temperature=0.6,
                        max_tokens=768,
                    )
                    source = "lm_studio"
                    model_used = lm_status.get("active_model")
                    server_online = True
                    diagnostic = f"Generated by LM Studio using model: {model_used}"
                    error_notice = None
                except LMStudioError as exc:
                    lm_err = f"LM Studio call failed ({exc})."
                    diagnostic = f"{diagnostic} | {lm_err}" if diagnostic else lm_err
                    error_notice = error_notice or lm_err
            elif pref == "lm_studio" or self._legacy_lm_mode:
                diagnostic = f"LM Studio offline ({lm_status.get('message')}). Used local knowledge base."

        # ---------------- 4. EDUCATIONAL FALLBACK ----------------
        if not response_text:
            response_text = self.get_fallback_response(prompt, chat_history=trimmed_history)
            source = "fallback"
            if not diagnostic:
                diagnostic = "Used offline educational maternal health guidance."

        # ---------------- 5. HIGH-RISK SAFETY ENRICHMENT & SAME-LANGUAGE ASSURANCE ----------------
        if risk_level == "High" and source != "emergency_override":
            response_text += (
                "\n\n_(Safety reminder: Your recent health log showed a High Risk status—please stay closely connected "
                "with your ASHA worker or doctor for individualized care.)_"
            )

        final_response = response_text
        if target_lang != "English" and not self._has_target_script(final_response, target_lang):
            final_response = self.translate_text(final_response, target_lang)

        return {
            "response": final_response,
            "is_emergency": False,
            "source": source,
            "model": model_used,
            "server_online": server_online,
            "detected_language": target_lang,
            "diagnostic": diagnostic,
            "error_notice": error_notice,
        }

    def process_voice_turn(
        self,
        audio_data: Any,
        voice_service: Any,
        tts_service: Optional[Any] = None,
        chat_history: Optional[List[Dict[str, Any]]] = None,
        user_context: Optional[Dict[str, Any]] = None,
        language_name: str = "English",
        provider_preference: Optional[str] = None,
        synthesize_audio: bool = False,
    ) -> Dict[str, Any]:
        """
        Modular voice turn pipeline (STT -> Conversational AI -> Optional TTS).
        Provides a clean turn-based interface ready for future Gemini Live API adapters.
        """
        rec = voice_service.transcribe_audio_data(audio_data, language_name=language_name)
        if rec.get("status") != "success" or not str(rec.get("text") or "").strip():
            return {
                "status": rec.get("status", "error"),
                "transcript": "",
                "message": rec.get("message", "Could not transcribe audio."),
                "ai_result": None,
                "audio_bytes": None,
            }

        transcript = rec["text"].strip()
        ai_res = self.process_message(
            prompt=transcript,
            chat_history=chat_history,
            user_context=user_context,
            language_name=language_name,
            provider_preference=provider_preference,
        )
        audio_bytes = None
        if synthesize_audio and tts_service is not None and ai_res.get("response"):
            try:
                audio_bytes = tts_service.synthesize(
                    ai_res["response"],
                    language_name=ai_res.get("detected_language", language_name),
                )
            except Exception:
                audio_bytes = None

        return {
            "status": "success",
            "transcript": transcript,
            "message": "ok",
            "ai_result": ai_res,
            "audio_bytes": audio_bytes,
        }
