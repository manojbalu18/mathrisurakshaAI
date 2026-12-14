"""
Modular Prescription Vision, Preprocessing & Recognition Service for Maatri Suraksha AI.

Supports:
1. Vision-Language Models (when API/local VLM credentials are configured via environment variables):
   - Gemini Vision (`GEMINI_API_KEY` / `GOOGLE_API_KEY`)
   - OpenAI-compatible Vision (`OPENAI_API_KEY` or LM Studio Vision model via `LM_STUDIO_VISION_MODEL`)
2. Cross-Platform Local OCR + Clinical Structure Engine (zero external API keys, Windows & Linux compatible):
   - OpenCV image preprocessing (upscaling, denoising, illumination/CLAHE contrast, deskewing, sharpening)
   - PyMuPDF (`pymupdf`) digital PDF extraction & high-DPI rasterization
   - RapidOCR (`rapidocr-onnxruntime`) ONNX neural OCR with per-line confidence scores

Medical Safety Design:
- Never invents medicines, dosages, frequencies, or missing prescription dates.
- Ignores irrelevant clinic metadata, degrees, addresses, phone numbers, vitals, and diagnosis lines.
- Assigns honest High / Medium / Low confidence and flags uncertain fields for manual verification.
"""

from abc import ABC, abstractmethod
import base64
import datetime
import hashlib
import io
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image, ImageOps
import requests

import config


SUPPORTED_PRESCRIPTION_EXTENSIONS = ("pdf", "jpg", "jpeg", "png")

UNABLE_TO_IDENTIFY_MSG = "Unable to confidently identify this medicine. Please verify manually."

# Lazy singleton for local RapidOCR engine so model weights load once per process
_RAPIDOCR_ENGINE = None

# Month lookup for natural-language dates like "14 Aug 2026" or "Aug 14, 2026"
_MONTHS_MAP = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

# Qualification & clinic tokens to strip from doctor names / ignore as medicines
_QUALIFICATIONS_RE = re.compile(
    r"\b(?:M\.?B\.?B\.?S\.?|M\.?D\.?|M\.?S\.?|D\.?G\.?O\.?|D\.?N\.?B\.?|"
    r"M\.?R\.?C\.?O\.?G\.?|F\.?R\.?C\.?O\.?G\.?|B\.?A\.?M\.?S\.?|B\.?H\.?M\.?S\.?|"
    r"B\.?D\.?S\.?|F\.?C\.?P\.?S\.?|OBG|OBGYN|GYN(?:ECOLOGY)?|OBSTETRICS|"
    r"CONSULTANT|PHYSICIAN|SURGEON|GYNA?ECOLOGIST|REG\.?\s*NO\.?\s*[:\-]?\s*\w+)\b",
    re.IGNORECASE,
)

_IGNORED_LINE_RE = re.compile(
    r"(?:"
    r"^\s*(?:hospital|clinic|nursing\s*home|maternity\s*(?:home|care|centre|center)|"
    r"medical\s*(?:centre|center|hall)|polyclinic|diagnostics?|pharmacy|dispensary)\b"
    r"|^\s*(?:address|addr|opp\.?|near|road|street|st\.|nagar|colony|sector|phase|"
    r"district|dist\.|pin\s*[:\-]?|city|state)\b"
    r"|^\s*(?:ph|phone|mob|mobile|tel|contact|helpline|emergency|whatsapp|email|"
    r"website|www\.|http|opd\s*timings?|timings?|reg\.?\s*no|registration|mci|nmc|kmc|tsmc|lic)\b"
    r"|^\s*(?:patient(?:\s*name)?|name|age|sex|gender|uhid|op\s*no|ip\s*no|mr\s*no|id\s*no)\s*[:\-]"
    r"|^\s*(?:diagnosis|dx|provisional\s*diagnosis|c/o|chief\s*complaints?|complaints?|"
    r"h/o|history|p/h|o/e|examination|vitals?|bp|blood\s*pressure|pulse|pr|temp|"
    r"spo2|wt|weight|ht|height|hb%?|hemoglobin|lmp|edd|pog|gravida|para|"
    r"g\d+p\d+|investigations?|lab\s*tests?|usg|ultrasound|scan|advice|diet(?:ary)?|"
    r"follow[\s\-]*up|review\s*(?:after|on)|next\s*visit|signature|sign|doctor'?s?\s*sign|stamp)\b"
    r"|\b\d{10}\b|\+91[\s\-]?\d{5,}"
    r")",
    re.IGNORECASE,
)

_FORM_PREFIX_RE = re.compile(
    r"^(?:tab\.?|tal\.?|tah\.?|t\.|tablet|cap\.?|capsule|syp\.?|syrup|inj\.?|injection|"
    r"drops?|oint\.?|ointment|gel|cream|powder|sachet|sol\.?|solution|"
    r"susp\.?|suspension|lotion|inhaler)\b\.?\s*",
    re.IGNORECASE,
)

_DOSAGE_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:mg|mcg|g|gm|ml|iu|units?|%)"
    r"(?:\s*[+/]\s*\d+(?:\.\d+)?\s*(?:mg|mcg|g|gm|ml|iu|units?|%))?\b",
    re.IGNORECASE,
)

_FREQUENCY_PATTERNS = [
    (re.compile(r"\b(?:once\s+daily|once\s+a\s+day|od|q\.?d\.?|1\s*-\s*0\s*-\s*0|0\s*-\s*0\s*-\s*1|0\s*-\s*1\s*-\s*0)\b", re.I), "Once daily"),
    (re.compile(r"\b(?:twice\s+daily|twice\s+a\s+day|two\s+times\s+a\s+day|bd|b\.?d\.?|bid|1\s*-\s*0\s*-\s*1)\b", re.I), "Twice daily"),
    (re.compile(r"\b(?:thrice\s+daily|three\s+times\s+(?:a\s+)?day|tds|t\.?d\.?s\.?|tid|1\s*-\s*1\s*-\s*1)\b", re.I), "Thrice daily"),
    (re.compile(r"\b(?:four\s+times\s+(?:a\s+)?day|qid|q\.?i\.?d\.?|1\s*-\s*1\s*-\s*1\s*-\s*1)\b", re.I), "Four times a day"),
    (re.compile(r"\b(?:at\s+bedtime|hs|h\.?s\.?|every\s+night)\b", re.I), "At bedtime"),
    (re.compile(r"\b(?:sos|s\.?o\.?s\.?|as\s+needed|when\s+required)\b", re.I), "As needed (SOS)"),
]

_DURATION_RE = re.compile(
    r"(?:for|x|×)?\s*(\d+)\s*(days?|wks?|weeks?|months?|yrs?|years?)\b",
    re.IGNORECASE,
)

_TIMING_RE = re.compile(
    r"\b(?:after\s+(?:breakfast|lunch|dinner|food|meals?)|"
    r"before\s+(?:breakfast|lunch|dinner|food|meals?)|"
    r"with\s+(?:breakfast|lunch|dinner|food|meals?|milk|water)|"
    r"on\s+an?\s+empty\s+stomach|empty\s+stomach|"
    r"at\s+bedtime|at\s+night|in\s+the\s+morning|morning|evening|night)\b",
    re.IGNORECASE,
)

_SPECIAL_INSTR_RE = re.compile(
    r"\b(?:(?:take\s+)?as\s+(?:directed|advised|prescribed)|"
    r"do\s+not\s+[^,.;]+|avoid\s+[^,.;]+|drink\s+(?:plenty|extra)\s+[^,.;]+|"
    r"monitor\s+[^,.;]+|for\s+(?:fever|pain|nausea|acidity|bp)|if\s+[^,.;]+|"
    r"with\s+plenty\s+of\s+water)\b",
    re.IGNORECASE,
)


def compute_file_hash(file_bytes: bytes) -> str:
    """Compute SHA-256 hex digest for deduplicating uploaded prescriptions."""
    return hashlib.sha256(file_bytes or b"").hexdigest()


# ==============================================================================
# IMAGE PREPROCESSING PIPELINE (Handwriting & Print Enhancement)
# ==============================================================================

def _estimate_skew_angle(gray: np.ndarray) -> float:
    """Estimate document tilt angle in degrees within (-15, 15) using ink pixels."""
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    _, thresh = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    coords = np.column_stack(np.where(thresh > 0))
    if len(coords) < 120:
        return 0.0
    rect = cv2.minAreaRect(coords[:, ::-1].astype(np.float32))
    angle = float(rect[-1])
    if angle < -45.0:
        angle = 90.0 + angle
    elif angle > 45.0:
        angle = angle - 90.0
    if 0.35 < abs(angle) < 15.0:
        return angle
    return 0.0


def preprocess_prescription_image(img_bytes: bytes) -> Tuple[Optional[np.ndarray], Optional[bytes]]:
    """
    Preprocess prescription image for handwriting & printed recognition:
    1. Respect EXIF orientation
    2. Upscale small/low-res images cleanly with bicubic interpolation
    3. Reduce camera/paper noise while preserving pen stroke edges
    4. Apply adaptive CLAHE contrast enhancement when contrast is low/uneven
    5. Deskew meaningfully tilted captures
    6. Gentle unsharp mask for thin pen strokes
    Returns (preprocessed_rgb_ndarray, preprocessed_png_bytes).
    """
    if not img_bytes:
        return None, None
    try:
        pil_img = Image.open(io.BytesIO(img_bytes))
        pil_img = ImageOps.exif_transpose(pil_img).convert("RGB")
    except Exception:
        return None, None

    arr = np.array(pil_img)
    h, w = arr.shape[:2]

    # Resolution improvement: bring width into optimal [1600, 2600] px band
    if w < 1600:
        scale = min(3.0, 1600.0 / max(1, w))
        arr = cv2.resize(arr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_CUBIC)
    elif w > 2800:
        scale = 2600.0 / w
        arr = cv2.resize(arr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)

    # Gentle denoising preserving thin stroke edges
    denoised = cv2.fastNlMeansDenoisingColored(arr, None, 5, 5, 7, 21)

    # Apply CLAHE selectively so crisp white backgrounds don't get paper-grain amplified
    gray_pre = cv2.cvtColor(denoised, cv2.COLOR_RGB2GRAY)
    p5, p95 = np.percentile(gray_pre, (5, 95))
    if (p95 - p5) < 160:
        lab = cv2.cvtColor(denoised, cv2.COLOR_RGB2LAB)
        l_ch, a_ch, b_ch = cv2.split(lab)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        enhanced_l = clahe.apply(l_ch)
        contrast_rgb = cv2.cvtColor(cv2.merge((enhanced_l, a_ch, b_ch)), cv2.COLOR_LAB2RGB)
    else:
        contrast_rgb = denoised

    # Deskew tilted scans (skip tiny < 1.8 deg jitter caused by uneven line lengths)
    gray = cv2.cvtColor(contrast_rgb, cv2.COLOR_RGB2GRAY)
    skew = _estimate_skew_angle(gray)
    if 1.8 < abs(skew) < 15.0:
        ch, cw = contrast_rgb.shape[:2]
        rot_m = cv2.getRotationMatrix2D((cw // 2, ch // 2), skew, 1.0)
        contrast_rgb = cv2.warpAffine(
            contrast_rgb,
            rot_m,
            (cw, ch),
            flags=cv2.INTER_CUBIC,
            borderMode=cv2.BORDER_REPLICATE,
        )

    # Gentle unsharp mask to crisp thin pen strokes
    gaussian = cv2.GaussianBlur(contrast_rgb, (0, 0), 1.0)
    sharpened = cv2.addWeighted(contrast_rgb, 1.25, gaussian, -0.25, 0)

    out_buf = io.BytesIO()
    Image.fromarray(sharpened).save(out_buf, format="PNG")
    return sharpened, out_buf.getvalue()


# ==============================================================================
# PDF LOADING & RASTERIZATION (Cross-platform via PyMuPDF)
# ==============================================================================

def _load_pdf_pages(pdf_bytes: bytes, max_pages: int = 4) -> Tuple[str, List[bytes]]:
    """
    Extract digital text and render high-DPI PNG page images from PDF bytes via PyMuPDF.
    Returns (digital_text, list_of_page_png_bytes).
    """
    try:
        import pymupdf
    except ImportError:
        return "", []

    digital_chunks: List[str] = []
    page_pngs: List[bytes] = []
    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        try:
            limit = min(len(doc), max_pages)
            for idx in range(limit):
                page = doc.load_page(idx)
                txt = (page.get_text("text") or "").strip()
                if txt:
                    digital_chunks.append(txt)
                pix = page.get_pixmap(dpi=250, alpha=False)
                page_pngs.append(pix.tobytes("png"))
        finally:
            doc.close()
    except Exception:
        return "", []

    return "\n".join(digital_chunks).strip(), page_pngs


# ==============================================================================
# CONSERVATIVE CLINICAL FIELD & OCR NORMALIZATION HELPERS
# ==============================================================================

def _parse_date_string(raw_text: str) -> str:
    """
    Extract and normalize prescription date to YYYY-MM-DD ONLY when explicitly present.
    Never returns today's date as a fallback.
    """
    if not raw_text:
        return ""

    # 1. Numeric date formats: YYYY-MM-DD, DD/MM/YYYY, DD-MM-YYYY (tolerates OCR spaces around - or /)
    for m in re.finditer(
        r"(?:date\s*[:\-]?\s*)?\b(\d{4}\s*[-/]\s*\d{1,2}\s*[-/]\s*\d{1,2}|\d{1,2}\s*[-/]\s*\d{1,2}\s*[-/]\s*\d{2,4})\b",
        raw_text,
        re.IGNORECASE,
    ):
        token = re.sub(r"\s+", "", m.group(1))
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y", "%m/%d/%Y"):
            try:
                dt = datetime.datetime.strptime(token, fmt)
                if 1990 <= dt.year <= 2035:
                    return dt.strftime("%Y-%m-%d")
            except ValueError:
                continue

    # 2. Month-name formats: 14 Aug 2026 or Aug 14, 2026
    m_alpha = re.search(
        r"\b(\d{1,2})\s+([A-Za-z]{3,9})[,\s]+(\d{4})\b",
        raw_text,
    )
    if m_alpha:
        day, mon_str, yr = int(m_alpha.group(1)), m_alpha.group(2).lower(), int(m_alpha.group(3))
        if mon_str in _MONTHS_MAP and 1 <= day <= 31 and 1990 <= yr <= 2035:
            try:
                return datetime.date(yr, _MONTHS_MAP[mon_str], day).strftime("%Y-%m-%d")
            except ValueError:
                pass

    return ""


def _duration_to_days(duration_str: str) -> Optional[int]:
    """Convert an explicit duration string like '30 days' or '2 weeks' into day count."""
    if not duration_str:
        return None
    m = _DURATION_RE.search(duration_str)
    if not m:
        return None
    qty = int(m.group(1))
    unit = m.group(2).lower()
    if unit.startswith("day"):
        return qty
    if unit.startswith("wk") or unit.startswith("week"):
        return qty * 7
    if unit.startswith("month"):
        return qty * 30
    if unit.startswith("yr") or unit.startswith("year"):
        return qty * 365
    return None


def compute_end_date(start_date: str, duration: str) -> str:
    """Compute inclusive end date (YYYY-MM-DD) ONLY when both start_date and duration are explicit."""
    dur_days = _duration_to_days(duration)
    if not start_date or not dur_days or dur_days <= 0:
        return ""
    try:
        sd = datetime.datetime.strptime(start_date.strip(), "%Y-%m-%d").date()
        return (sd + datetime.timedelta(days=dur_days - 1)).strftime("%Y-%m-%d")
    except ValueError:
        return ""


def _clean_doctor_name(raw_line: str) -> str:
    """Extract clean doctor name, stripping MBBS/MD/clinic degrees & phone clutter."""
    m = re.search(r"\b((?:Dr\.?|Doctor)\s+[A-Za-z][A-Za-z.\s]{1,50})", raw_line)
    if not m:
        return ""
    name = m.group(1)
    # Cut at comma or qualification token
    name = re.split(r"[,;|\(\)]", name)[0]
    name = _QUALIFICATIONS_RE.sub("", name)
    name = re.sub(r"\s+", " ", name).strip(" .,-:")
    if name.lower().startswith("dr ") and not name.lower().startswith("dr. "):
        name = "Dr. " + name[3:].strip()
    return name


def _normalize_handwritten_ocr_tokens(line: str) -> Tuple[str, bool]:
    """
    Conservatively normalize known OCR character confusions strictly inside
    explicit numeric/dosage/frequency tokens (e.g., '5oomg' -> '500mg', '0D' -> 'OD').
    Returns (normalized_line, had_ambiguous_fix).
    Never invents numbers or words.
    """
    ambiguous = False
    out = line

    def _fix_num_unit(m: re.Match) -> str:
        nonlocal ambiguous
        raw_num, unit = m.group(1), m.group(2)
        mapped = raw_num.translate(str.maketrans("OoDdSsIlZz", "0000551122"))
        if mapped != raw_num and mapped.isdigit():
            ambiguous = True
            return f"{mapped}{unit}"
        return m.group(0)

    # Fix numeric dose/duration prefixes attached to units (only if starts with digit or dosage letter)
    new_out = re.sub(
        r"\b(\d[0-9OoDdSsIlZz]{0,3}|[Ss][0Oo]{1,3})\s*(mg|mcg|gm|ml|iu|days?|wks?|weeks?|months?)\b",
        _fix_num_unit,
        out,
        flags=re.IGNORECASE,
    )
    if new_out != out:
        out = new_out

    # Fix '0D' -> 'OD' when standing alone
    new_out2 = re.sub(r"\b0D\b", "OD", out)
    if new_out2 != out:
        ambiguous = True
        out = new_out2

    # Fix 'Tal.' / 'Tah.' -> 'Tab.' and ensure space after form prefix (e.g. 'Tab.Labetalol' -> 'Tab. Labetalol')
    new_out3 = re.sub(r"^(?:Tal|Tah)\.", "Tab.", out, flags=re.IGNORECASE)
    if new_out3 != out:
        ambiguous = True
        out = new_out3
    out = re.sub(r"^((?:Tab|Cap|Syp|Inj|Oint|Sol|Susp)\.)(?=[A-Za-z])", r"\1 ", out, flags=re.IGNORECASE)

    return out, ambiguous


def _is_candidate_medicine_line(line: str) -> bool:
    """Return True strictly for lines representing a prescribed medicine, excluding clinic/diagnosis clutter."""
    s = re.sub(r"^(?:rx|r/x)\b[:\s\-]*", "", line.strip(), flags=re.IGNORECASE).strip()
    if len(s) < 4:
        return False
    if _IGNORED_LINE_RE.search(s):
        return False
    if _clean_doctor_name(s) and not _FORM_PREFIX_RE.match(s) and not _DOSAGE_RE.search(s):
        return False
    if _FORM_PREFIX_RE.match(s):
        return True
    if _DOSAGE_RE.search(s):
        return True
    if any(pat.search(s) for pat, _ in _FREQUENCY_PATTERNS):
        return True
    if re.match(r"^\d+[\.)]\s*[A-Za-z]{3,}", s):
        return True
    return False


def _clean_medicine_name(line: str) -> str:
    """Extract clean medicine name from a prescription line without inventing missing details."""
    s = re.sub(r"^\s*\d+[\.)\-:]\s*", "", line).strip()
    s = re.sub(r"^(?:rx|r/x)\b[:\s\-]*", "", s, flags=re.IGNORECASE).strip()
    if " - " in s:
        s = s.split(" - ", 1)[0].strip()

    for cut_re in [
        _SPECIAL_INSTR_RE,
        _TIMING_RE,
        re.compile(r"\b(?:for|x|×)\s*\d+\s*(?:days?|wks?|weeks?|months?)\b", re.I),
        re.compile(r"\b(?:once\s+daily|twice\s+daily|thrice\s+daily|three\s+times\s+a\s+day|four\s+times\s+a\s+day|1\s*-\s*0\s*-\s*1|1\s*-\s*0\s*-\s*0|0\s*-\s*0\s*-\s*1|1\s*-\s*1\s*-\s*1|od|bd|tds|bid|tid|qid|hs|sos)\b", re.I),
        re.compile(r"\b\d+\s*(?:tab(?:let)?s?|cap(?:sule)?s?|drops?|ml)\b", re.I),
    ]:
        m = cut_re.search(s)
        if m and m.start() > 3:
            s = s[:m.start()].strip()

    m_dose = _DOSAGE_RE.search(s)
    if m_dose and m_dose.start() > 3:
        s = s[:m_dose.start()].strip()

    return re.sub(r"[\s,\-–:;]+$", "", s).strip()


def _finalize_medicine_entry(
    raw_med: Dict[str, Any],
    prescribed_date: str,
    ocr_score: Optional[float] = None,
    had_ambiguity: bool = False,
) -> Dict[str, Any]:
    """Normalize a candidate medicine item, compute confidence, and flag uncertain fields."""
    name = re.sub(r"\s+", " ", str(raw_med.get("medicine_name") or "")).strip()
    dosage = re.sub(r"\s+", " ", str(raw_med.get("dosage") or "")).strip()
    frequency = re.sub(r"\s+", " ", str(raw_med.get("frequency") or "")).strip()
    duration = re.sub(r"\s+", " ", str(raw_med.get("duration") or "")).strip()
    timing = re.sub(r"\s+", " ", str(raw_med.get("timing_instructions") or "")).strip()
    special = re.sub(r"\s+", " ", str(raw_med.get("special_instructions") or "")).strip()

    start_date = str(raw_med.get("start_date") or "").strip() or prescribed_date
    end_date = str(raw_med.get("end_date") or "").strip()
    if not end_date and start_date and duration:
        end_date = compute_end_date(start_date, duration)

    uncertain = [str(f).strip() for f in (raw_med.get("uncertain_fields") or []) if str(f).strip()]

    # Flag genuinely unreadable or absent clinical fields (never fabricate values)
    if len(name) < 3 or re.search(r"[?~|_]{2,}|[^\x00-\x7F]", name):
        if "medicine_name" not in uncertain:
            uncertain.append("medicine_name")
    if not dosage and "dosage" not in uncertain:
        uncertain.append("dosage")
    if not frequency and "frequency" not in uncertain:
        uncertain.append("frequency")
    if not duration and "duration" not in uncertain:
        uncertain.append("duration")

    model_conf = str(raw_med.get("confidence") or "").strip().title()
    if model_conf not in {"High", "Medium", "Low"}:
        model_conf = ""

    # Determine honest confidence
    if model_conf:
        confidence = model_conf
    else:
        score = float(ocr_score) if ocr_score is not None else 0.85
        core_missing = int(not dosage) + int(not frequency) + int(len(name) < 3)
        if score < 0.72 or len(name) < 3 or core_missing >= 2:
            confidence = "Low"
        elif had_ambiguity or core_missing == 1 or not duration or score < 0.85:
            confidence = "Medium"
        else:
            confidence = "High"

    if confidence == "Low" and "medicine_name" not in uncertain and (ocr_score is not None and ocr_score < 0.72):
        uncertain.append("handwriting_clarity")

    needs_review = confidence in {"Low", "Medium"} or len(uncertain) > 0
    uncertainty_msg = UNABLE_TO_IDENTIFY_MSG if confidence == "Low" or "medicine_name" in uncertain else ""

    return {
        "medicine_name": name,
        "dosage": dosage,
        "frequency": frequency,
        "duration": duration,
        "timing_instructions": timing,
        "special_instructions": special,
        "confidence": confidence,
        "uncertain_fields": uncertain,
        "needs_review": needs_review,
        "uncertainty_message": uncertainty_msg,
        "start_date": start_date,
        "end_date": end_date,
    }


def _structure_ocr_lines(scored_lines: List[Tuple[str, float]]) -> Dict[str, Any]:
    """
    Parse spatially ordered OCR lines [(line_text, confidence_score)] into structured
    prescription metadata and medicines while excluding non-prescription clutter.
    """
    doctor_name = ""
    prescribed_date = ""
    medicines: List[Dict[str, Any]] = []

    # 1. Scan top lines for doctor name & explicit date (never default date to today)
    for raw_ln, _ in scored_lines[:15]:
        if not doctor_name:
            cand_doc = _clean_doctor_name(raw_ln)
            if cand_doc:
                doctor_name = cand_doc
        if not prescribed_date:
            cand_date = _parse_date_string(raw_ln)
            if cand_date:
                prescribed_date = cand_date

    # If date wasn't in top lines, scan full list before leaving blank
    if not prescribed_date:
        for raw_ln, _ in scored_lines:
            cand_date = _parse_date_string(raw_ln)
            if cand_date:
                prescribed_date = cand_date
                break

    # 2. Extract medicine lines and ignore clinic/vitals/diagnosis lines
    for raw_ln, conf_score in scored_lines:
        ln, had_ambig = _normalize_handwritten_ocr_tokens(raw_ln.strip())
        if not _is_candidate_medicine_line(ln):
            # If the previous line was a medicine and this line adds pure instruction/timing without clinic markers, merge it
            if medicines and not _IGNORED_LINE_RE.search(ln) and (
                _TIMING_RE.search(ln) or any(p.search(ln) for p, _ in _FREQUENCY_PATTERNS) or _DURATION_RE.search(ln)
            ):
                prev = medicines[-1]
                combined = f"{prev['__raw']} {ln}"
                prev["__raw"] = combined
                if not prev["dosage"]:
                    dm = _DOSAGE_RE.search(ln)
                    if dm:
                        prev["dosage"] = dm.group(0).strip()
                if not prev["frequency"]:
                    for pat, label in _FREQUENCY_PATTERNS:
                        fm = pat.search(ln)
                        if fm:
                            prev["frequency"] = f"{fm.group(0).strip()} ({label})" if fm.group(0).strip().upper() in {"OD", "BD", "TDS", "TID", "QID", "HS", "SOS", "1-0-0", "1-0-1", "1-1-1", "0-0-1", "0-1-0"} else fm.group(0).strip()
                            break
                if not prev["duration"]:
                    dur_m = _DURATION_RE.search(ln)
                    if dur_m:
                        prev["duration"] = f"{dur_m.group(1)} {dur_m.group(2)}".strip()
                if not prev["timing_instructions"]:
                    tm = [_m.group(0).strip() for _m in _TIMING_RE.finditer(ln)]
                    if tm:
                        prev["timing_instructions"] = ", ".join(dict.fromkeys(tm))
                if not prev["special_instructions"]:
                    sp = [_m.group(0).strip() for _m in _SPECIAL_INSTR_RE.finditer(ln)]
                    if sp:
                        prev["special_instructions"] = "; ".join(dict.fromkeys(sp))
            continue

        med_name = _clean_medicine_name(ln)
        if not med_name:
            continue

        dose_match = _DOSAGE_RE.search(ln)
        dosage = dose_match.group(0).strip() if dose_match else ""
        if not dosage:
            cnt_match = re.search(r"\b(\d+\s*(?:tab(?:let)?s?|cap(?:sule)?s?|drops?|puffs?|tsp))\b", ln, re.I)
            if cnt_match:
                dosage = cnt_match.group(1).strip()

        frequency = ""
        for pat, label in _FREQUENCY_PATTERNS:
            fm = pat.search(ln)
            if fm:
                raw_freq = fm.group(0).strip()
                frequency = (
                    f"{raw_freq} ({label})"
                    if label.lower() not in raw_freq.lower() and raw_freq.upper() in {"OD", "BD", "B.D.", "BID", "TDS", "T.D.S.", "TID", "QID", "HS", "SOS", "1-0-0", "1-0-1", "1-1-1", "0-0-1", "0-1-0"}
                    else raw_freq
                )
                break

        dur_match = _DURATION_RE.search(ln)
        duration = f"{dur_match.group(1)} {dur_match.group(2)}".strip() if dur_match else ""

        timing_matches = [tm.group(0).strip() for tm in _TIMING_RE.finditer(ln)]
        timing_instructions = ", ".join(dict.fromkeys(timing_matches))

        special_matches = [sp.group(0).strip() for sp in _SPECIAL_INSTR_RE.finditer(ln)]
        special_instructions = "; ".join(dict.fromkeys(special_matches))

        medicines.append({
            "medicine_name": med_name,
            "dosage": dosage,
            "frequency": frequency,
            "duration": duration,
            "timing_instructions": timing_instructions,
            "special_instructions": special_instructions,
            "__score": conf_score,
            "__ambig": had_ambig,
            "__raw": ln,
        })

    final_meds = [
        _finalize_medicine_entry(
            m,
            prescribed_date=prescribed_date,
            ocr_score=m.get("__score"),
            had_ambiguity=bool(m.get("__ambig")),
        )
        for m in medicines
    ]

    return {
        "doctor_name": doctor_name,
        "prescribed_date": prescribed_date,
        "date_missing": not bool(prescribed_date),
        "medicines": final_meds,
        "no_medicines_detected": len(final_meds) == 0,
    }


# ==============================================================================
# MODULAR OCR / VISION PROVIDERS
# ==============================================================================

_VISION_EXTRACTION_PROMPT = """You are a medical prescription reader assisting a maternal healthcare app.
Carefully examine the uploaded prescription image(s), including any handwriting.

Extract ONLY relevant prescription fields and return strictly valid JSON matching this schema:
{
  "doctor_name": "string (doctor name only without qualifications like MBBS/MD/DGO; empty string if unreadable)",
  "prescribed_date": "string in YYYY-MM-DD format ONLY if clearly written on the prescription; otherwise empty string '' — NEVER guess or use today's date",
  "medicines": [
    {
      "medicine_name": "exact prescribed medicine name as written (keep uncertain if unreadable)",
      "dosage": "strength or quantity as written (empty string if omitted or unreadable)",
      "frequency": "frequency as written, e.g., Twice daily / 1-0-1 / BD (empty string if omitted or unreadable)",
      "duration": "duration as written, e.g., 14 days (empty string if omitted)",
      "timing_instructions": "timing relative to meals/time of day if written (empty string if omitted)",
      "special_instructions": "any special instructions for this medicine if written (empty string if omitted)",
      "confidence": "High | Medium | Low",
      "uncertain_fields": ["list any unreadable, ambiguous, or missing field names"]
    }
  ]
}

CRITICAL MEDICAL SAFETY RULES:
1. IGNORE clinic names, addresses, phone numbers, registration numbers, doctor degrees (MBBS/MD/DGO), vitals (BP, Hb, weight), and diagnosis/complaints text — never output them as medicines.
2. NEVER invent missing medicines, dosages, frequencies, durations, or dates.
3. If handwriting for a medicine or field is blurry or ambiguous, set confidence to "Low" and include the uncertain field names in uncertain_fields.
4. If no medicines can be identified, return "medicines": [].
"""


def _parse_vlm_json_payload(raw_json_text: str) -> Optional[Dict[str, Any]]:
    """Parse and normalize JSON returned by a Vision-Language model."""
    if not raw_json_text:
        return None
    text = raw_json_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.DOTALL).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.DOTALL)
        if not m:
            return None
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            return None

    if not isinstance(data, dict):
        return None

    raw_doc = str(data.get("doctor_name") or "").strip()
    doc_name = _clean_doctor_name(raw_doc) or _QUALIFICATIONS_RE.sub("", raw_doc).strip(" ,.-:")

    raw_date = str(data.get("prescribed_date") or "").strip()
    norm_date = _parse_date_string(raw_date) if raw_date else ""

    meds = []
    for item in (data.get("medicines") or []):
        if not isinstance(item, dict):
            continue
        if not str(item.get("medicine_name") or "").strip():
            continue
        meds.append(_finalize_medicine_entry(item, prescribed_date=norm_date))

    return {
        "doctor_name": doc_name,
        "prescribed_date": norm_date,
        "date_missing": not bool(norm_date),
        "medicines": meds,
        "no_medicines_detected": len(meds) == 0,
    }


class BasePrescriptionProvider(ABC):
    """Modular interface for swappable OCR / Vision prescription providers."""

    name: str = "base"

    @abstractmethod
    def is_available(self) -> bool:
        """Return True if this provider is configured and ready."""

    @abstractmethod
    def extract(self, image_png_list: List[bytes], digital_text: str = "") -> Optional[Dict[str, Any]]:
        """Extract structured doctor_name, prescribed_date, and medicines."""


class GeminiVisionPrescriptionProvider(BasePrescriptionProvider):
    """Google Gemini Vision provider configured via GEMINI_API_KEY / GOOGLE_API_KEY env var."""

    name = "gemini_vision"

    def _get_api_key(self) -> str:
        config.load_project_env()
        return (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()

    def is_available(self) -> bool:
        return bool(self._get_api_key())

    def extract(self, image_png_list: List[bytes], digital_text: str = "") -> Optional[Dict[str, Any]]:
        api_key = self._get_api_key()
        if not api_key or not image_png_list:
            return None

        model = (os.environ.get("GEMINI_VISION_MODEL") or "gemini-2.5-flash").strip()
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

        parts: List[Dict[str, Any]] = [{"text": _VISION_EXTRACTION_PROMPT}]
        for png_bytes in image_png_list[:4]:
            parts.append({
                "inlineData": {
                    "mimeType": "image/png",
                    "data": base64.b64encode(png_bytes).decode("ascii"),
                }
            })

        payload = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
            },
        }
        try:
            resp = requests.post(
                url,
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=payload,
                timeout=30,
            )
            if resp.status_code != 200:
                return None
            body = resp.json()
            candidates = body.get("candidates") or []
            if not candidates:
                return None
            text_out = "".join(
                p.get("text", "")
                for p in (candidates[0].get("content", {}).get("parts") or [])
                if isinstance(p, dict)
            )
            return _parse_vlm_json_payload(text_out)
        except Exception:
            return None


class OpenAICompatibleVisionProvider(BasePrescriptionProvider):
    """OpenAI Vision or local LM Studio Vision provider via OpenAI-compatible chat API."""

    def __init__(self, mode: str = "openai"):
        self.mode = mode
        self.name = "openai_vision" if mode == "openai" else "lm_studio_vision"

    def _get_endpoint_config(self) -> Tuple[str, str, str]:
        config.load_project_env()
        if self.mode == "openai":
            key = (os.environ.get("OPENAI_API_KEY") or "").strip()
            model = (os.environ.get("OPENAI_VISION_MODEL") or "gpt-4o-mini").strip()
            url = (os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
            return url, key, model

        # LM Studio local Vision mode (only active when LM_STUDIO_VISION_MODEL is set)
        vision_model = (os.environ.get("LM_STUDIO_VISION_MODEL") or "").strip()
        url = (os.environ.get("LM_STUDIO_CHAT_ENDPOINT") or f"{config.LM_STUDIO_BASE_URL}/chat/completions").strip()
        key = (os.environ.get("LM_STUDIO_API_KEY") or "lm-studio").strip()
        return url, (key if vision_model else ""), vision_model

    def is_available(self) -> bool:
        _, key, model = self._get_endpoint_config()
        return bool(key and model)

    def extract(self, image_png_list: List[bytes], digital_text: str = "") -> Optional[Dict[str, Any]]:
        url, key, model = self._get_endpoint_config()
        if not key or not model or not image_png_list:
            return None

        content: List[Dict[str, Any]] = [{"type": "text", "text": _VISION_EXTRACTION_PROMPT}]
        for png_bytes in image_png_list[:3]:
            b64 = base64.b64encode(png_bytes).decode("ascii")
            content.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{b64}", "detail": "high"},
            })

        try:
            resp = requests.post(
                url,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "temperature": 0.0,
                    "messages": [{"role": "user", "content": content}],
                },
                timeout=35,
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
            text_out = data["choices"][0]["message"]["content"]
            return _parse_vlm_json_payload(text_out)
        except Exception:
            return None


def _get_rapidocr_engine():
    """Return cached cross-platform RapidOCR engine instance."""
    global _RAPIDOCR_ENGINE
    if _RAPIDOCR_ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR
        _RAPIDOCR_ENGINE = RapidOCR()
    return _RAPIDOCR_ENGINE


def _group_ocr_boxes_into_lines(ocr_result: List[Any]) -> List[Tuple[str, float]]:
    """Order RapidOCR detections top-to-bottom and merge same-row boxes into coherent lines."""
    if not ocr_result:
        return []

    items = []
    for box, txt, conf in ocr_result:
        ys = [pt[1] for pt in box]
        xs = [pt[0] for pt in box]
        height = max(1.0, max(ys) - min(ys))
        items.append({
            "text": str(txt).strip(),
            "conf": float(conf),
            "y_mid": sum(ys) / len(ys),
            "x_min": min(xs),
            "height": height,
        })

    items.sort(key=lambda it: (it["y_mid"], it["x_min"]))
    lines: List[List[Dict[str, Any]]] = []
    for it in items:
        if not it["text"]:
            continue
        if not lines:
            lines.append([it])
            continue
        last_line = lines[-1]
        avg_y = sum(x["y_mid"] for x in last_line) / len(last_line)
        tol = max(14.0, 0.55 * max(it["height"], last_line[0]["height"]))
        if abs(it["y_mid"] - avg_y) <= tol:
            last_line.append(it)
        else:
            lines.append([it])

    ordered: List[Tuple[str, float]] = []
    for row in lines:
        row.sort(key=lambda x: x["x_min"])
        joined_text = " ".join(x["text"] for x in row).strip()
        min_conf = min(x["conf"] for x in row)
        if joined_text:
            ordered.append((joined_text, min_conf))
    return ordered


class LocalRapidOCRPrescriptionProvider(BasePrescriptionProvider):
    """Cross-platform offline RapidOCR + PyMuPDF clinical prescription extractor."""

    name = "local_rapidocr"

    def is_available(self) -> bool:
        try:
            _get_rapidocr_engine()
            return True
        except Exception:
            return False

    def extract(self, image_png_list: List[bytes], digital_text: str = "") -> Optional[Dict[str, Any]]:
        if digital_text and len(digital_text.strip()) >= 12:
            scored = [(ln.strip(), 0.96) for ln in digital_text.splitlines() if ln.strip()]
            parsed = _structure_ocr_lines(scored)
            if parsed["medicines"] or parsed["doctor_name"] or parsed["prescribed_date"]:
                return parsed

        if not image_png_list:
            return None

        engine = _get_rapidocr_engine()
        all_lines: List[Tuple[str, float]] = []
        for png_bytes in image_png_list[:4]:
            try:
                pil = Image.open(io.BytesIO(png_bytes)).convert("RGB")
                arr = np.array(pil)
                res, _ = engine(arr)
                if res:
                    all_lines.extend(_group_ocr_boxes_into_lines(res))
            except Exception:
                continue

        if not all_lines:
            return {
                "doctor_name": "",
                "prescribed_date": "",
                "date_missing": True,
                "medicines": [],
                "no_medicines_detected": True,
            }
        return _structure_ocr_lines(all_lines)


def get_available_providers(preferred: Optional[str] = None) -> List[BasePrescriptionProvider]:
    """
    Return ordered list of modular OCR/Vision providers.
    Checks env override `PRESCRIPTION_OCR_PROVIDER` or `preferred` argument first.
    """
    candidates: List[BasePrescriptionProvider] = [
        GeminiVisionPrescriptionProvider(),
        OpenAICompatibleVisionProvider("openai"),
        OpenAICompatibleVisionProvider("lm_studio"),
        LocalRapidOCRPrescriptionProvider(),
    ]
    pref = (preferred or os.environ.get("PRESCRIPTION_OCR_PROVIDER") or "").strip().lower()
    if pref:
        candidates.sort(key=lambda p: 0 if p.name == pref else 1)
    return [p for p in candidates if p.is_available()]


# ==============================================================================
# PUBLIC PRESCRIPTION ANALYSIS API
# ==============================================================================

def analyze_prescription(
    file_bytes: bytes,
    filename: str,
    provider: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Analyze an uploaded or camera-scanned prescription (PDF, JPG, JPEG, PNG).
    Runs preprocessing + modular Vision/OCR extraction and returns structured fields ONLY.
    Never invents medicines, dosages, frequencies, or missing dates.
    """
    if not file_bytes:
        return {
            "status": "empty",
            "provider": "none",
            "doctor_name": "",
            "prescribed_date": "",
            "date_missing": True,
            "medicines": [],
            "no_medicines_detected": True,
            "preview_image_bytes": None,
            "error": "Uploaded file is empty.",
        }

    ext = os.path.splitext(filename or "")[1].lower().lstrip(".")
    if ext not in SUPPORTED_PRESCRIPTION_EXTENSIONS:
        return {
            "status": "unsupported",
            "provider": "none",
            "doctor_name": "",
            "prescribed_date": "",
            "date_missing": True,
            "medicines": [],
            "no_medicines_detected": True,
            "preview_image_bytes": None,
            "error": f"Unsupported format '.{ext}'. Supported formats: PDF, JPG, JPEG, PNG.",
        }

    digital_text = ""
    raw_pages: List[bytes] = []
    if ext == "pdf":
        digital_text, raw_pages = _load_pdf_pages(file_bytes)
        if not raw_pages and not digital_text:
            return {
                "status": "error",
                "provider": "none",
                "doctor_name": "",
                "prescribed_date": "",
                "date_missing": True,
                "medicines": [],
                "no_medicines_detected": True,
                "preview_image_bytes": None,
                "error": "Could not open PDF file. Please verify it is a valid prescription PDF.",
            }
    else:
        raw_pages = [file_bytes]

    preprocessed_pages: List[bytes] = []
    for page_bytes in raw_pages:
        _, proc_png = preprocess_prescription_image(page_bytes)
        if proc_png:
            preprocessed_pages.append(proc_png)

    if ext != "pdf" and not preprocessed_pages:
        return {
            "status": "error",
            "provider": "none",
            "doctor_name": "",
            "prescribed_date": "",
            "date_missing": True,
            "medicines": [],
            "no_medicines_detected": True,
            "preview_image_bytes": None,
            "error": "Could not decode uploaded image.",
        }

    preview_bytes = preprocessed_pages[0] if preprocessed_pages else (raw_pages[0] if raw_pages else None)

    for prov in get_available_providers(preferred=provider):
        parsed = prov.extract(preprocessed_pages, digital_text=digital_text)
        if parsed is not None:
            return {
                "status": "ok",
                "provider": prov.name,
                "doctor_name": parsed.get("doctor_name", ""),
                "prescribed_date": parsed.get("prescribed_date", ""),
                "date_missing": bool(parsed.get("date_missing", not parsed.get("prescribed_date"))),
                "medicines": parsed.get("medicines", []),
                "no_medicines_detected": len(parsed.get("medicines", [])) == 0,
                "preview_image_bytes": preview_bytes,
                "error": None,
            }

    return {
        "status": "empty",
        "provider": "none",
        "doctor_name": "",
        "prescribed_date": "",
        "date_missing": True,
        "medicines": [],
        "no_medicines_detected": True,
        "preview_image_bytes": preview_bytes,
        "error": "No medicines could be recognized automatically. Please verify or add medicines manually.",
    }


# ==============================================================================
# COMPATIBILITY WRAPPERS (if called by external helpers/tests)
# ==============================================================================

def extract_prescription_text(file_bytes: bytes, filename: str) -> Dict[str, Any]:
    """Compatibility helper summarizing structured extraction via LocalRapidOCR."""
    res = analyze_prescription(file_bytes, filename)
    lines = []
    if res.get("doctor_name"):
        lines.append(res["doctor_name"])
    if res.get("prescribed_date"):
        lines.append(f"Date: {res['prescribed_date']}")
    for m in res.get("medicines", []):
        parts = [m.get("medicine_name", ""), m.get("dosage", ""), m.get("frequency", ""), m.get("duration", ""), m.get("timing_instructions", "")]
        lines.append(" ".join(p for p in parts if p).strip())
    return {
        "text": "\n".join(lines).strip(),
        "method": res.get("provider", "none"),
        "status": res.get("status", "empty"),
        "error": res.get("error"),
    }


def parse_prescription_text(raw_text: str) -> Dict[str, Any]:
    """Parse raw text conservatively using the structured clinical line parser."""
    if not raw_text or not raw_text.strip():
        return {
            "doctor_name": "",
            "prescribed_date": "",
            "date_missing": True,
            "medicines": [],
            "requires_manual_entry": True,
        }
    scored = [(ln.strip(), 0.92) for ln in raw_text.splitlines() if ln.strip()]
    res = _structure_ocr_lines(scored)
    res["requires_manual_entry"] = res.get("no_medicines_detected", True)
    return res
