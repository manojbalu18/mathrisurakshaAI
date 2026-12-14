import datetime
import io
import os
import tempfile
import unittest
from unittest.mock import patch
import zlib
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

import database
from prescription_service import (
    GeminiVisionPrescriptionProvider,
    UNABLE_TO_IDENTIFY_MSG,
    analyze_prescription,
    compute_end_date,
    compute_file_hash,
    extract_prescription_text,
    parse_prescription_text,
)


def _build_minimal_pdf(text: str) -> bytes:
    """Create a minimal single-page FlateDecode PDF containing text."""
    escaped = (
        text.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
    )
    lines = escaped.splitlines() or [escaped]
    stream_cmds = ["BT", "/F1 12 Tf", "50 750 Td"]
    for idx, line in enumerate(lines):
        if idx > 0:
            stream_cmds.append("0 -18 Td")
        stream_cmds.append(f"({line}) Tj")
    stream_cmds.append("ET")
    compressed = zlib.compress("\n".join(stream_cmds).encode("latin-1"))

    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        (
            f"4 0 obj << /Length {len(compressed)} /Filter /FlateDecode >>\nstream\n".encode("ascii")
            + compressed
            + b"\nendstream endobj\n"
        ),
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(buf.tell())
        buf.write(obj)
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.write(
        f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return buf.getvalue()


def _build_rx_image(
    lines,
    font_path: str = "C:/Windows/Fonts/arial.ttf",
    size: int = 28,
    angle: float = 0.0,
    noise: bool = False,
    ink=(15, 35, 105),
) -> bytes:
    """Render synthetic printed or handwritten prescription image with optional tilt and camera noise."""
    img = Image.new("RGB", (1250, 950), (252, 250, 245))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype(font_path, size)
    except Exception:
        font = ImageFont.load_default()
    y = 40
    for ln in lines:
        draw.text((50, y), ln, fill=ink, font=font)
        y += int(size * 1.65)
    if angle:
        img = img.rotate(angle, expand=True, fillcolor=(252, 250, 245))
    arr = np.array(img)
    if noise:
        rng = np.random.default_rng(7)
        arr = np.clip(arr.astype(np.int16) + rng.normal(0, 14, arr.shape), 0, 255).astype(np.uint8)
        arr = cv2.GaussianBlur(arr, (3, 3), 0)
    out = io.BytesIO()
    Image.fromarray(arr).save(out, format="PNG")
    return out.getvalue()


class TestPrescriptionRecognitionScenarios(unittest.TestCase):
    def test_1_clear_printed_prescription_filters_irrelevant_clinic_and_diagnosis(self):
        png_bytes = _build_rx_image([
            "SRI MATERNITY HOSPITAL & RESEARCH CENTRE",
            "Dr. Ananya Rao, MBBS, MD (OBG), DGO",
            "Reg No: TSMC-48291 | Ph: +91 9876543210 | Jubilee Hills, Hyderabad",
            "Patient Name: Lakshmi | Age: 26 | BP: 120/80 mmHg",
            "Diagnosis: Mild Pregnancy Anemia, Pedal Edema",
            "Date: 05/08/2026",
            "Rx",
            "Tab. Ferrous Ascorbate 100mg once daily for 30 days after lunch",
            "Tab. Shelcal 500mg twice daily for 30 days after meals",
            "Follow up after 4 weeks with CBC report",
        ])
        res = analyze_prescription(png_bytes, "printed_rx.png")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["doctor_name"], "Dr. Ananya Rao")
        self.assertEqual(res["prescribed_date"], "2026-08-05")
        self.assertFalse(res["date_missing"])
        self.assertEqual(len(res["medicines"]), 2)

        med_names = [m["medicine_name"].lower() for m in res["medicines"]]
        self.assertTrue(any("ferrous" in n for n in med_names))
        self.assertTrue(any("shelcal" in n for n in med_names))
        # Irrelevant clinic, address, diagnosis, and follow-up must NEVER become medicines
        joined = " ".join(med_names)
        for noise_tok in ["hospital", "hyderabad", "9876543210", "anemia", "edema", "follow up", "mbbs"]:
            self.assertNotIn(noise_tok, joined)

    def test_2_clear_handwritten_prescription_multi_medicine(self):
        png_bytes = _build_rx_image(
            [
                "Dr. Kavitha Reddy, MBBS, DGO",
                "City Clinic, Road No 4, Mob: 9988776655",
                "Date: 14-08-2026",
                "Rx",
                "Tab. Labetalol 100mg twice daily for 14 days after food",
                "Cap. Pregabalin 75mg at bedtime x 10 days",
            ],
            font_path="C:/Windows/Fonts/segoepr.ttf",
            size=30,
            angle=2.0,
        )
        res = analyze_prescription(png_bytes, "handwritten_clear.png")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["doctor_name"], "Dr. Kavitha Reddy")
        self.assertEqual(res["prescribed_date"], "2026-08-14")
        self.assertGreaterEqual(len(res["medicines"]), 2)
        names = [m["medicine_name"].lower() for m in res["medicines"]]
        self.assertTrue(any("labetalo" in n for n in names))
        self.assertTrue(any("pregabalin" in n for n in names))
        self.assertFalse(any(n.startswith("rx ") for n in names))
        self.assertEqual(res["medicines"][0]["dosage"], "100mg")
        self.assertEqual(res["medicines"][0]["duration"], "14 days")

    def test_3_poor_handwritten_prescription_flags_low_confidence_uncertainty(self):
        png_bytes = _build_rx_image(
            [
                "Dr. Ramesh Kumar",
                "Tab. Paracetamol 500mg SOS for fever",
                "Tab. Ondansetron",
            ],
            font_path="C:/Windows/Fonts/MISTRAL.TTF",
            size=38,
            angle=-3.5,
            noise=True,
            ink=(110, 120, 145),
        )
        res = analyze_prescription(png_bytes, "handwritten_poor.png")
        self.assertEqual(res["status"], "ok")
        # Must not hallucinate missing dates to today's date
        self.assertEqual(res["prescribed_date"], "")
        self.assertTrue(res["date_missing"])
        # Any uncertain/incomplete medicine must be flagged for manual verification
        self.assertGreaterEqual(len(res["medicines"]), 1)
        for med in res["medicines"]:
            self.assertTrue(med["needs_review"])
            if med["confidence"] == "Low":
                self.assertEqual(med["uncertainty_message"], UNABLE_TO_IDENTIFY_MSG)

    def test_4_missing_date_never_defaults_to_today(self):
        png_bytes = _build_rx_image(
            [
                "Dr. Kavitha Reddy",
                "Rx",
                "Tab. Labetalol 100mg twice daily for 14 days after food",
            ],
            font_path="C:/Windows/Fonts/segoepr.ttf",
            size=30,
        )
        res = analyze_prescription(png_bytes, "no_date.png")
        self.assertEqual(res["prescribed_date"], "")
        self.assertTrue(res["date_missing"])
        self.assertNotEqual(res["prescribed_date"], datetime.date.today().strftime("%Y-%m-%d"))
        self.assertEqual(res["medicines"][0]["start_date"], "")
        self.assertEqual(res["medicines"][0]["end_date"], "")

    def test_5_unclear_dosage_leaves_dosage_blank_and_flags_review(self):
        png_bytes = _build_rx_image(
            [
                "Dr. Sita Devi",
                "Date: 2026-07-19",
                "Rx",
                "Tab. Methyldopa take as directed",
                "Syp. Cremaffin 15ml at bedtime for 5 days",
            ],
            font_path="C:/Windows/Fonts/Inkfree.ttf",
            size=34,
            angle=1.5,
            noise=True,
        )
        res = analyze_prescription(png_bytes, "unclear_dosage.png")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["prescribed_date"], "2026-07-19")
        meth = [m for m in res["medicines"] if "methyldopa" in m["medicine_name"].lower()]
        self.assertTrue(meth, f"Expected Methyldopa in {res['medicines']}")
        self.assertEqual(meth[0]["dosage"], "")
        self.assertEqual(meth[0]["frequency"], "")
        self.assertEqual(meth[0]["confidence"], "Low")
        self.assertIn("dosage", meth[0]["uncertain_fields"])

    def test_6_pdf_extraction_multiple_medicines(self):
        pdf_bytes = _build_minimal_pdf(
            "City Maternity Care, Reg No 9981\n"
            "Dr. Ananya Rao, MBBS, MD\n"
            "Date: 2026-09-12\n"
            "Diagnosis: Hypothyroidism\n"
            "Rx\n"
            "Tab. Thyronorm 50mcg once daily for 30 days before breakfast\n"
            "Tab. Ondansetron 4mg twice daily for 5 days before food"
        )
        res = analyze_prescription(pdf_bytes, "multi_meds.pdf")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["doctor_name"], "Dr. Ananya Rao")
        self.assertEqual(res["prescribed_date"], "2026-09-12")
        self.assertEqual(len(res["medicines"]), 2)
        self.assertIsNotNone(res["preview_image_bytes"])

    def test_7_conservative_parsing_never_invents_medicines(self):
        parsed = parse_prescription_text("Clinic Timing: 9am-2pm\nPatient weight 58kg\nBP: 118/76\nDiagnosis: Healthy pregnancy")
        self.assertTrue(parsed["requires_manual_entry"])
        self.assertEqual(parsed["medicines"], [])

    def test_8_unsupported_and_empty_inputs(self):
        self.assertEqual(analyze_prescription(b"hello", "notes.txt")["status"], "unsupported")
        self.assertEqual(analyze_prescription(b"", "empty.png")["status"], "empty")

    def test_9_gemini_vision_provider_structured_json_with_env_key(self):
        sample_png = _build_rx_image(["Dr. Rao", "Tab. Thyronorm 50mcg OD"])
        fake_response_json = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": (
                                    '{"doctor_name": "Dr. Kavitha Sharma, MBBS", '
                                    '"prescribed_date": "", '
                                    '"medicines": [{"medicine_name": "Tab. Thyronorm", '
                                    '"dosage": "50mcg", "frequency": "OD", '
                                    '"duration": "", "timing_instructions": "Before breakfast", '
                                    '"special_instructions": "Empty stomach", '
                                    '"confidence": "Medium", "uncertain_fields": ["duration"]}]}'
                                )
                            }
                        ]
                    }
                }
            ]
        }

        class _FakeResp:
            status_code = 200
            def json(self):
                return fake_response_json

        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-dummy-key"}):
            with patch("prescription_service.requests.post", return_value=_FakeResp()) as mock_post:
                res = analyze_prescription(sample_png, "hw.png", provider="gemini_vision")

        self.assertTrue(mock_post.called)
        self.assertEqual(res["provider"], "gemini_vision")
        self.assertEqual(res["doctor_name"], "Dr. Kavitha Sharma")
        self.assertEqual(res["prescribed_date"], "")
        self.assertTrue(res["date_missing"])
        self.assertEqual(len(res["medicines"]), 1)
        self.assertEqual(res["medicines"][0]["confidence"], "Medium")
        self.assertEqual(res["medicines"][0]["special_instructions"], "Empty stomach")

    def test_compute_end_date(self):
        self.assertEqual(compute_end_date("2026-09-01", "10 days"), "2026-09-10")
        self.assertEqual(compute_end_date("2026-09-01", "2 weeks"), "2026-09-14")
        self.assertEqual(compute_end_date("", "10 days"), "")


class TestPrescriptionPersistenceAndIsolation(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_rx.db")

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_save_persistence_duplicate_guard_and_patient_isolation(self):
        fhash = compute_file_hash(b"sample-rx-bytes-patient-a")
        meds = [
            {
                "medicine_name": "Tab. Thyronorm",
                "dosage": "50mcg",
                "frequency": "Once daily",
                "duration": "30 days",
                "timing_instructions": "Before breakfast",
                "special_instructions": "Take on empty stomach",
                "start_date": "2026-09-12",
                "end_date": "2026-10-11",
            }
        ]

        res1 = database.save_verified_prescription(
            patient_id="MAT-A1",
            file_hash=fhash,
            file_name="rx_a.png",
            file_type="png",
            doctor_name="Dr. Ananya Rao",
            prescribed_date="2026-09-12",
            raw_ocr_text="",
            extraction_method="local_rapidocr",
            medicines=meds,
            db_path=self.db_path,
        )
        self.assertEqual(res1["status"], "saved")
        self.assertEqual(res1["reminders_created"], 1)

        dup = database.save_verified_prescription(
            patient_id="MAT-A1",
            file_hash=fhash,
            file_name="rx_a.png",
            file_type="png",
            doctor_name="Dr. Ananya Rao",
            prescribed_date="2026-09-12",
            raw_ocr_text="",
            extraction_method="local_rapidocr",
            medicines=meds,
            db_path=self.db_path,
        )
        self.assertEqual(dup["status"], "duplicate")
        self.assertEqual(dup["reminders_created"], 0)

        rems_a = database.get_patient_prescription_reminders("MAT-A1", db_path=self.db_path)
        rems_b = database.get_patient_prescription_reminders("MAT-B2", db_path=self.db_path)
        self.assertEqual(len(rems_a), 1)
        self.assertEqual(rems_a[0]["special_instructions"], "Take on empty stomach")
        self.assertEqual(rems_b, [])

        rem_id = rems_a[0]["id"]
        self.assertFalse(database.update_prescription_reminder_status(rem_id, "MAT-B2", "Taken", db_path=self.db_path))
        self.assertTrue(database.update_prescription_reminder_status(rem_id, "MAT-A1", "Taken", db_path=self.db_path))
        self.assertEqual(database.get_patient_prescription_reminders("MAT-A1", db_path=self.db_path)[0]["status"], "Taken")


if __name__ == "__main__":
    unittest.main()
