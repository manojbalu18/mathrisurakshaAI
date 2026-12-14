import os
import unittest
from unittest.mock import MagicMock, patch
import requests
from streamlit.testing.v1 import AppTest

import config
from ai_service import AIService
from gemini_client import GeminiAuthError, GeminiChatClient, GeminiRateLimitError
from lm_studio_client import LMStudioClient
from tts_service import TTSService


REPO_ROOT = os.path.dirname(os.path.abspath(__file__))


class TestGeminiChatClient(unittest.TestCase):
    def test_1_missing_api_key_handled_gracefully(self):
        client = GeminiChatClient(api_key="", model="gemini-3.8-flash")
        status = client.check_connection()
        self.assertFalse(status["online"])
        self.assertIn("GEMINI_API_KEY", status["message"])
        with self.assertRaises(GeminiAuthError):
            client.create_chat_completion([{"role": "user", "content": "Hello"}])

    def test_2_reads_model_from_env_without_hardcoding(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "k-test", "GEMINI_CHAT_MODEL": "gemini-3.8-flash"}):
            client = GeminiChatClient()
            self.assertEqual(client.get_model_name(), "gemini-3.8-flash")
            status = client.check_connection()
            self.assertTrue(status["online"])
            self.assertEqual(status["model"], "gemini-3.8-flash")

    def test_3_multi_turn_payload_and_rate_limit_handling(self):
        GeminiChatClient._cooldown_until = 0.0
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "In your second trimester, gentle walking is generally safe."}]}}]
        }

        client = GeminiChatClient(api_key="test-key-never-logged", model="gemini-3.8-flash", min_interval_sec=0.0)
        history_turns = [
            {"role": "user", "content": "I am 20 weeks pregnant."},
            {"role": "assistant", "content": "Congratulations on reaching week 20!"},
            {"role": "user", "content": "Is walking safe for me right now?"},
        ]

        with patch("gemini_client.requests.post", return_value=mock_resp) as mock_post:
            reply = client.create_chat_completion(history_turns, system_instruction="Be safe.")

        self.assertIn("second trimester", reply)
        sent_url = mock_post.call_args[0][0]
        sent_json = mock_post.call_args[1]["json"]
        self.assertIn("gemini-3.8-flash:generateContent", sent_url)
        self.assertEqual(len(sent_json["contents"]), 3)
        self.assertEqual(sent_json["contents"][1]["role"], "model")
        self.assertEqual(sent_json["systemInstruction"]["parts"][0]["text"], "Be safe.")

        # Test HTTP 429 triggers rate limit exception & never leaks key
        rl_resp = MagicMock()
        rl_resp.status_code = 429
        with patch("gemini_client.requests.post", return_value=rl_resp):
            with self.assertRaises(GeminiRateLimitError) as ctx:
                client.create_chat_completion([{"role": "user", "content": "Hi"}])
            self.assertNotIn("test-key-never-logged", str(ctx.exception))
        GeminiChatClient._cooldown_until = 0.0


class TestAIServiceCapabilities(unittest.TestCase):
    def setUp(self):
        GeminiChatClient._cooldown_until = 0.0

    def test_4_conversational_context_followup_with_gemini(self):
        captured_payloads = []

        class _FakeResp:
            status_code = 200
            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": "Yes, spacing iron and calcium tablets by 2 hours helps absorption."}]}}]}

        def fake_post(url, headers=None, json=None, timeout=None):
            captured_payloads.append(json)
            return _FakeResp()

        gem = GeminiChatClient(api_key="test-key", model="gemini-3.8-flash", min_interval_sec=0.0)
        lm_offline = LMStudioClient(base_url="http://127.0.0.1:59998/v1", timeout=1)
        svc = AIService(client=lm_offline, gemini_client=gem, provider="auto")

        history = [
            {"role": "user", "content": "I am prescribed iron and calcium tablets."},
            {"role": "assistant", "content": "Those are common supplements during pregnancy."},
        ]
        ctx = {
            "consent_granted": True,
            "pregnancy_week": 24,
            "trimester": "2nd Trimester",
            "upcoming_appointment": "PHC Clinic on 2026-12-20",
        }
        with patch("gemini_client.requests.post", side_effect=fake_post):
            res = svc.process_message(
                "Can I take both of them together at night?",
                chat_history=history,
                user_context=ctx,
                language_name="English",
            )

        self.assertEqual(res["source"], "gemini")
        self.assertEqual(res["model"], "gemini-3.8-flash")
        self.assertFalse(res["is_emergency"])
        self.assertIn("2 hours", res["response"])
        sys_txt = captured_payloads[0]["systemInstruction"]["parts"][0]["text"]
        self.assertIn("Week 24", sys_txt)
        self.assertIn("2nd Trimester", sys_txt)
        self.assertIn("PHC Clinic", sys_txt)
        self.assertEqual(len(captured_payloads[0]["contents"]), 3)

    def test_5_history_trimming_and_consent_opt_out(self):
        svc = AIService(
            client=LMStudioClient(base_url="http://127.0.0.1:59998/v1", timeout=1),
            gemini_client=GeminiChatClient(api_key=""),
            provider="auto",
        )
        long_hist = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"Turn {i} text"} for i in range(30)]
        trimmed = svc._trim_chat_history(long_hist, max_messages=12)
        self.assertEqual(len(trimmed), 12)
        self.assertEqual(trimmed[-1]["content"], "Turn 29 text")

        # Consent = False must omit all personal context
        ctx_prompt = svc._build_patient_context_prompt({
            "consent_granted": False,
            "mother_name": "SecretName",
            "pregnancy_week": 30,
        })
        self.assertEqual(ctx_prompt, "")

    def test_6_multilingual_detection_and_marathi_support(self):
        svc = AIService(gemini_client=GeminiChatClient(api_key=""))
        self.assertEqual(svc.detect_language("मुझे तीसरे महीने में कमजोरी लग रही है", "English"), "Hindi")
        self.assertEqual(svc.detect_language("मला पाचव्या महिन्यात थकवा जाणवत आहे", "English"), "Marathi")
        self.assertEqual(svc.detect_language("నాకు గర్భధారణ సమయంలో ఏ ఆహారం మంచిది?", "English"), "Telugu")
        self.assertEqual(svc.detect_language("கர்ப்ப காலத்தில் என்ன உணவு சாப்பிடலாம்?", "English"), "Tamil")
        self.assertEqual(svc.detect_language("ಗರ್ಭಾವಸ್ಥೆಯಲ್ಲಿ ಯಾವ ಆಹಾರ ಒಳ್ಳೆಯದು?", "English"), "Kannada")
        self.assertEqual(svc.detect_language("Please answer in Kannada about hydration", "English"), "Kannada")

    def test_7_emergency_symptom_escalation_across_languages(self):
        svc = AIService(
            client=LMStudioClient(base_url="http://127.0.0.1:59998/v1", timeout=1),
            gemini_client=GeminiChatClient(api_key="test-key"),
            provider="gemini",
        )
        for danger_prompt in [
            "I am having severe abdominal pain and heavy bleeding",
            "My sister is having seizures and cannot breathe",
            "నాకు తీవ్రమైన కడుపు నొప్పి మరియు రక్తస్రావం అవుతోంది",
            "मला तीव्र पोटदुखी आणि रक्तस्त्राव होत आहे",
        ]:
            res = svc.process_message(danger_prompt, language_name="English")
            self.assertTrue(res["is_emergency"], danger_prompt)
            self.assertEqual(res["source"], "emergency_override")

    def test_8_api_failure_and_missing_key_graceful_fallback(self):
        gem = GeminiChatClient(api_key="test-key", model="gemini-3.8-flash", min_interval_sec=0.0)
        lm_offline = LMStudioClient(base_url="http://127.0.0.1:59998/v1", timeout=1)
        svc = AIService(client=lm_offline, gemini_client=gem, provider="auto")

        with patch("gemini_client.requests.post", side_effect=requests.Timeout("timed out")):
            res = svc.process_message("What should I know about breastfeeding?", language_name="English")

        self.assertEqual(res["source"], "fallback")
        self.assertIn("Breastfeeding", res["response"])
        self.assertIn("timed out", (res.get("error_notice") or "").lower())

        # Unclear question asks for gentle clarification rather than guessing
        clarify = svc.process_message("help", language_name="English")
        self.assertEqual(clarify["source"], "fallback")
        self.assertIn("more detail", clarify["response"].lower())

    def test_9_voice_turn_pipeline(self):
        class _FakeVoice:
            def transcribe_audio_data(self, audio_data, language_name="English"):
                return {"status": "success", "text": "What should I eat in pregnancy for iron?"}

        svc = AIService(
            client=LMStudioClient(base_url="http://127.0.0.1:59998/v1", timeout=1),
            gemini_client=GeminiChatClient(api_key=""),
            provider="auto",
        )
        turn = svc.process_voice_turn(
            audio_data=b"dummy",
            voice_service=_FakeVoice(),
            tts_service=TTSService(),
            language_name="English",
            synthesize_audio=True,
        )
        self.assertEqual(turn["status"], "success")
        self.assertIn("iron", turn["transcript"].lower())
        self.assertIsNotNone(turn["ai_result"])
        self.assertIsNotNone(turn["audio_bytes"])


class TestAIAssistantSessionIsolationUI(unittest.TestCase):
    def test_10_patient_session_isolation_and_new_chat_ui(self):
        os.chdir(REPO_ROOT)
        at = AppTest.from_file(os.path.join(REPO_ROOT, "app.py"), default_timeout=30)
        at.session_state["logged_in"] = True
        at.session_state["role"] = "Mother"
        at.session_state["unique_id"] = "MAT-ISO-1"
        at.session_state["mother_name"] = "Patient One"
        at.session_state["language"] = "English"
        at.session_state["mother_page"] = "AI Health Assistant"

        with patch("gemini_client.GeminiChatClient.create_chat_completion", return_value="General pregnancy nutrition includes folate, iron, and safe hydration."):
            at.run()
            self.assertFalse(at.exception, f"Chat UI exception: {at.exception}")
            at.chat_input[0].set_value("What nutrients support pregnancy?").run()
            self.assertFalse(at.exception)

        hist_1 = at.session_state["ai_messages_MAT-ISO-1"]
        self.assertGreaterEqual(len(hist_1), 3)
        self.assertTrue(any("What nutrients support pregnancy?" in m["content"] for m in hist_1))

        # Switch to Patient Two in same app context -> completely isolated conversation history!
        at.session_state["unique_id"] = "MAT-ISO-2"
        at.session_state["mother_name"] = "Patient Two"
        at.run()
        self.assertFalse(at.exception)
        hist_2 = at.session_state["ai_messages_MAT-ISO-2"]
        self.assertEqual(len(hist_2), 1)
        self.assertFalse(any("What nutrients support pregnancy?" in m["content"] for m in hist_2))


if __name__ == "__main__":
    unittest.main()
