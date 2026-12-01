import re
import cv2
import numpy as np
import time
import threading
import importlib
from pathlib import Path
from typing import Any

try:
    from rapidocr_onnxruntime import RapidOCR
    _OCR_ENGINE = RapidOCR(use_cls=False)
except Exception as _ocr_err:
    print(f"[OpenCV Warning] RapidOCR unavailable ({_ocr_err}), using fast color+contour mode.")
    _OCR_ENGINE = None

BANKNOTE_SPECS = {
    500: {"name": "₹500 Note", "color_hex": "#3b82f6", "bgr": (246, 130, 59), "motif": "Red Fort"},
    200: {"name": "₹200 Note", "color_hex": "#f59e0b", "bgr": (11, 158, 245), "motif": "Sanchi Stupa"},
    100: {"name": "₹100 Note", "color_hex": "#a855f7", "bgr": (247, 85, 168), "motif": "Rani ki Vav"},
    50:  {"name": "₹50 Note",  "color_hex": "#06b6d4", "bgr": (212, 182, 6),  "motif": "Hampi Chariot"},
    20:  {"name": "₹20 Note",  "color_hex": "#84cc16", "bgr": (22, 204, 132), "motif": "Ellora Caves"},
    10:  {"name": "₹10 Note",  "color_hex": "#b45309", "bgr": (9, 83, 180),   "motif": "Sun Temple"},
    5:   {"name": "₹5 Coin",   "color_hex": "#38bdf8", "bgr": (248, 189, 56), "motif": "Ashoka Pillar"},
    2:   {"name": "₹2 Coin",   "color_hex": "#94a3b8", "bgr": (184, 163, 148), "motif": "National Emblem"},
    1:   {"name": "₹1 Coin",   "color_hex": "#cbd5e1", "bgr": (225, 213, 203), "motif": "Grain & Emblem"},
}

VALID_DENOMS = {1, 2, 5, 10, 20, 50, 100, 200, 500}
DENOM_REGEX = re.compile(r"(?<!\d)(500|200|100|50|20|10)(?!\d)")
COIN_DENOM_REGEX = re.compile(r"(?<!\d)(20|10|5|2|1)(?!\d)")
YEAR_REGEX = re.compile(r"\b(?:19\d{2}|20[0-3]\d)\b")
SERIAL_SKIP_REGEX = re.compile(r"\b\d?[A-Z]{2,3}\s*[/\-]?\s*\d{4,6}\b|\b\d{5,}\b")
CURRENCY_WORDS = ("RESERVE", "BANK", "INDIA", "RUPEE", "RUPEES", "GUARANTEED", "CENTRAL", "GOVERNOR", "BHARTIYA")


def _normalize_ocr_token(token: str) -> str:
    """
    Fixes common OCR digit confusions (e.g. '5O0' -> '500', '1OO' -> '100', 'S00' -> '500')
    only on tokens that already look numeric or start with a currency prefix.
    """
    cleaned = re.sub(r"(?:₹|RS\.?|INR)\s*", "", token.upper()).strip()
    if not cleaned:
        return ""
    # Replace lookalike letters with digits inside short numeric-like chunks
    def fix_chunk(m):
        chunk = m.group(0)
        if not any(ch.isdigit() for ch in chunk) and chunk not in {"SOO", "IOO", "LOO", "SO", "IO", "ZO"}:
            return chunk
        return (
            chunk.replace("O", "0")
            .replace("Q", "0")
            .replace("D", "0")
            .replace("I", "1")
            .replace("L", "1")
            .replace("S", "5")
            .replace("Z", "2")
        )

    return re.sub(r"[A-Z0-9]+", fix_chunk, cleaned)


def _enhance_for_ocr(img_bgr):
    """Applies mild CLAHE luminance contrast enhancement for dim/glare phone camera frames."""
    lab = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))
    l_eq = clahe.apply(l_ch)
    return cv2.cvtColor(cv2.merge((l_eq, a_ch, b_ch)), cv2.COLOR_LAB2BGR)


def _extract_ocr_votes(result, allow_single_digit: bool = False):
    denom_votes = {}
    denom_counts = {}
    has_currency_text = False
    serial_found = None
    regex = COIN_DENOM_REGEX if allow_single_digit else DENOM_REGEX

    for item in result or []:
        if len(item) < 3:
            continue
        raw_text = str(item[1]).strip()
        conf = float(item[2])
        upper = raw_text.upper()

        if any(word in upper for word in CURRENCY_WORDS):
            has_currency_text = True

        serial_match = re.search(r"\b\d?[A-Z]{2,3}[\s/\-]?\d{5,6}\b", upper)
        if serial_match and not serial_found:
            serial_found = serial_match.group(0)

        cleaned_for_denom = SERIAL_SKIP_REGEX.sub(" ", upper)
        cleaned_for_denom = YEAR_REGEX.sub(" ", cleaned_for_denom)
        cleaned_for_denom = re.sub(r"\b(?:19|20)\s+[0-3]\d\b", " ", cleaned_for_denom)
        cleaned_for_denom = re.sub(r"\bF\s*\d+\b", " ", cleaned_for_denom)
        cleaned_for_denom = _normalize_ocr_token(cleaned_for_denom)

        for m in regex.finditer(cleaned_for_denom):
            val = int(m.group(1))
            if val in VALID_DENOMS:
                weight = conf * (1.30 if val >= 100 else 1.0)
                denom_votes[val] = denom_votes.get(val, 0.0) + weight
                denom_counts[val] = denom_counts.get(val, 0) + 1

    return denom_votes, denom_counts, has_currency_text, serial_found


def run_ocr_on_note(note_bgr, allow_single_digit: bool = False):
    """
    Runs RapidOCR on a high-res banknote/coin crop, returning (denom, conf, has_currency_text, serial_found).
    Falls back to CLAHE contrast-enhanced pass if raw frame has low contrast.
    """
    if _OCR_ENGINE is None or note_bgr is None or note_bgr.size == 0:
        return None, 0.0, False, None

    try:
        nh, nw = note_bgr.shape[:2]
        max_dim = max(nh, nw)
        ocr_img = note_bgr
        # Preserve crisp numeral resolution (480..760px) instead of downscaling to blurry 320px
        if max_dim > 760:
            scale = 720.0 / max_dim
            ocr_img = cv2.resize(note_bgr, (int(nw * scale), int(nh * scale)), interpolation=cv2.INTER_AREA)
        elif max_dim < 460:
            scale = 520.0 / max(1, max_dim)
            ocr_img = cv2.resize(note_bgr, (int(nw * scale), int(nh * scale)), interpolation=cv2.INTER_CUBIC)

        result, _ = _OCR_ENGINE(ocr_img, use_det=True, use_cls=False, use_rec=True)
        denom_votes, denom_counts, has_currency_text, serial_found = _extract_ocr_votes(result, allow_single_digit=allow_single_digit)

        if not denom_votes:
            enhanced = _enhance_for_ocr(ocr_img)
            result2, _ = _OCR_ENGINE(enhanced, use_det=True, use_cls=False, use_rec=True)
            denom_votes, denom_counts, has_currency_text2, serial_found2 = _extract_ocr_votes(result2, allow_single_digit=allow_single_digit)
            has_currency_text = has_currency_text or has_currency_text2
            serial_found = serial_found or serial_found2

        if denom_votes:
            best_denom = max(denom_votes, key=lambda k: denom_votes[k])
            hits = denom_counts[best_denom]
            base_conf = 0.88 if (has_currency_text or hits >= 2) else 0.76
            best_conf = min(0.99, max(base_conf, denom_votes[best_denom] / max(1, hits) + (0.06 if hits >= 2 else 0.0)))
            return best_denom, round(best_conf, 3), has_currency_text, serial_found

        return None, 0.0, has_currency_text, serial_found
    except Exception as e:
        print(f"[OCR Notice] {e}")
        return None, 0.0, False, None


RUPEESCAN_CLASSES = {
    0: 100,  # 100IndianRupees
    1: 10,   # 10IndianRupees
    2: 200,  # 200IndianRupees
    3: 20,   # 20IndianRupees
    4: 500,  # 500IndianRupees
    5: 50,   # 50IndianRupees
    6: 5,    # 5IndianRupees
}


def _load_rupeescan_yolo() -> tuple[str, Any] | None:
    """
    Loads RupeeScan YOLOv8n from ONNX (via onnxruntime, works even if torch DLLs are blocked)
    or falls back to .pt via ultralytics if PyTorch is permitted.
    """
    models_dir = Path(__file__).resolve().parent / "models"
    onnx_path = models_dir / "rupeescan_best.onnx"
    pt_path = models_dir / "rupeescan_best.pt"

    if onnx_path.exists():
        try:
            ort = importlib.import_module("onnxruntime")
            sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
            print(f"[RupeeScan YOLO] Loaded ONNX model: {onnx_path.name}")
            return ("onnx", sess)
        except Exception as exc:
            print(f"[RupeeScan YOLO Notice] Failed to load ONNX model ({exc})")

    if pt_path.exists():
        try:
            torch_mod = importlib.import_module("torch")
            YOLO = getattr(importlib.import_module("ultralytics"), "YOLO")
            model = YOLO(str(pt_path))
            model.model.eval()
            print(f"[RupeeScan YOLO] Loaded PyTorch model: {pt_path.name}")
            return ("pt", (model.model, torch_mod))
        except Exception as exc:
            print(f"[RupeeScan YOLO Notice] PyTorch model unavailable on this PC ({exc}); place rupeescan_best.onnx in cv_backend/models/ to enable YOLO via ONNX.")

    return None


class IndianCurrencyDetector:
    """
    Ultra-Fast (<15ms) White-Patch Normalized OpenCV Indian Banknote Recognizer
    built for continuously moving conveyor belts, with optional OCR verification.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._device_states = {}
        self._allow_180_pass = True
        self._sift = getattr(cv2, "SIFT_create")(nfeatures=450)
        self._bf = cv2.BFMatcher(cv2.NORM_L2)
        self._ref_banknotes = self._load_reference_notes()
        self._note_refs = [r for r in self._ref_banknotes if not r["is_coin"]]
        self._coin_refs = [r for r in self._ref_banknotes if r["is_coin"]]
        self._yolo = _load_rupeescan_yolo()

    def _run_rupeescan_yolo(self, frame_bgr, conf_thresh: float = 0.40):
        """Runs RupeeScan YOLOv8n (pure PyTorch or ONNX, no torchvision needed) and returns (denom, conf, bbox_480x270)."""
        if self._yolo is None or frame_bgr is None or frame_bgr.size == 0:
            return None, 0.0, None
        kind, engine = self._yolo
        fh, fw = frame_bgr.shape[:2]

        scale = min(640.0 / max(1, fw), 640.0 / max(1, fh))
        nw, nh = int(round(fw * scale)), int(round(fh * scale))
        resized = cv2.resize(frame_bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((640, 640, 3), 114, dtype=np.uint8)
        dw, dh = (640 - nw) // 2, (640 - nh) // 2
        canvas[dh:dh + nh, dw:dw + nw] = resized
        blob = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).transpose(2, 0, 1)[None].astype(np.float32) / 255.0

        if kind == "pt" and isinstance(engine, tuple):
            pt_model, torch_mod = engine
            with torch_mod.no_grad():
                out = pt_model(torch_mod.from_numpy(blob))
            raw = out[0] if isinstance(out, (list, tuple)) else out
            preds = raw[0].cpu().numpy().T  # (8400, 4+nc)
        else:
            sess: Any = engine
            inp_name = sess.get_inputs()[0].name
            preds = sess.run(None, {inp_name: blob})[0][0].T  # (8400, 4+nc)

        scores = preds[:, 4:]
        cls_ids = np.argmax(scores, axis=1)
        confs = scores[np.arange(len(scores)), cls_ids]
        keep = confs >= conf_thresh
        if not np.any(keep):
            return None, 0.0, None

        idx = int(np.argmax(confs[keep]))
        row = preds[keep][idx]
        cls_id = int(cls_ids[keep][idx])
        best_c = float(confs[keep][idx])
        best_d = RUPEESCAN_CLASSES.get(cls_id)
        if best_d is None:
            return None, 0.0, None

        cx, cy, bw, bh = row[:4]
        x1 = max(0.0, (cx - bw / 2.0 - dw) / scale)
        y1 = max(0.0, (cy - bh / 2.0 - dh) / scale)
        x2 = min(float(fw), (cx + bw / 2.0 - dw) / scale)
        y2 = min(float(fh), (cy + bh / 2.0 - dh) / scale)
        sx, sy = 480.0 / max(1, fw), 270.0 / max(1, fh)
        best_box = (int(x1 * sx), int(y1 * sy), max(1, int((x2 - x1) * sx)), max(1, int((y2 - y1) * sy)))
        return best_d, round(best_c, 3), best_box

    @staticmethod
    def _compute_ab_hist(bgr_img):
        hsv = cv2.cvtColor(bgr_img, cv2.COLOR_BGR2HSV)
        # Filter out low-saturation paper/border pixels so dominant ink hue separates Rs.200 vs Rs.20
        sat_mask = (hsv[:, :, 1] >= 35).astype(np.uint8) * 255
        if int(np.sum(sat_mask > 0)) < 100:
            sat_mask = None
        hist = cv2.calcHist([hsv], [0, 1], sat_mask, [24, 12], [0, 180, 0, 256])
        cv2.normalize(hist, hist, 0, 1, cv2.NORM_MINMAX)
        return hist

    def _load_reference_notes(self):
        ref_dir = Path(__file__).resolve().parent / "reference_notes"
        refs = []
        if not ref_dir.exists():
            print(f"[Reference Notes] Directory not found: {ref_dir}")
            return refs

        for p in sorted(ref_dir.glob("*.*")):
            if p.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
                continue
            parts = p.stem.split("_")
            if not parts or not parts[0].isdigit():
                continue
            denom = int(parts[0])
            if denom not in VALID_DENOMS:
                continue
            img = cv2.imread(str(p), cv2.IMREAD_COLOR)
            if img is None:
                continue
            is_coin = "_coin_" in p.name.lower()
            ih, iw = img.shape[:2]
            if is_coin and max(ih, iw) < 260:
                s = 300.0 / max(1, max(ih, iw))
                img = cv2.resize(img, (int(iw * s), int(ih * s)), interpolation=cv2.INTER_CUBIC)
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            kp, des = self._sift.detectAndCompute(gray, None)
            if des is not None and len(kp) >= 15:
                refs.append({
                    "name": p.name,
                    "denom": denom,
                    "is_coin": is_coin,
                    "shape": img.shape[:2],
                    "kp": kp,
                    "des": des,
                    "hist": self._compute_ab_hist(img),
                })
        print(f"[Reference Notes] Loaded {len(refs)} Old/New Indian note & coin references for SIFT matching.")
        return refs

    @staticmethod
    def _is_valid_homography(M, ref_shape, q_shape) -> bool:
        """Checks that the homography maps the reference box to a valid convex quad (prevents false positives)."""
        if M is None:
            return False
        rh, rw = ref_shape
        qh, qw = q_shape
        corners = np.array([[[0, 0]], [[rw, 0]], [[rw, rh]], [[0, rh]]], dtype=np.float32)
        try:
            # Map reference corners into query space using inverse homography
            inv_ok, M_inv = cv2.invert(M)
            if not inv_ok:
                return False
            proj = cv2.perspectiveTransform(corners, M_inv)
        except cv2.error:
            return False
        if not cv2.isContourConvex(proj.astype(np.int32)):
            return False
        area = float(cv2.contourArea(proj))
        q_area = float(max(1, qh * qw))
        return (0.06 * q_area) <= area <= (5.0 * q_area)

    def _match_reference_notes(self, note_bgr, is_circular: bool = False):
        """
        Matches a camera banknote/coin crop against stored Old & New references (1..500)
        using SIFT keypoints + RANSAC convex homography + HSV color correlation.
        """
        pool = self._coin_refs if is_circular else self._note_refs
        if not pool or note_bgr is None or note_bgr.size == 0:
            return None, 0.0, None, False

        nh, nw = note_bgr.shape[:2]
        if max(nh, nw) > 460:
            s = 440.0 / max(nh, nw)
            q_bgr = cv2.resize(note_bgr, (int(nw * s), int(nh * s)), interpolation=cv2.INTER_AREA)
        elif max(nh, nw) < 260:
            s = 300.0 / max(1, max(nh, nw))
            q_bgr = cv2.resize(note_bgr, (int(nw * s), int(nh * s)), interpolation=cv2.INTER_CUBIC)
        else:
            q_bgr = note_bgr

        q_gray = cv2.cvtColor(q_bgr, cv2.COLOR_BGR2GRAY)
        qkp, qdes = self._sift.detectAndCompute(q_gray, None)
        if qdes is None or len(qkp) < 12:
            return None, 0.0, None, False

        q_hist = self._compute_ab_hist(q_bgr)

        candidates = []
        for ref in pool:
            matches = self._bf.knnMatch(qdes, ref["des"], k=2)
            good = [pair[0] for pair in matches if len(pair) == 2 and pair[0].distance < 0.74 * pair[1].distance]
            if len(good) >= (7 if is_circular else 10):
                candidates.append((len(good), ref, good))

        if not candidates:
            return None, 0.0, None, False

        candidates.sort(key=lambda x: x[0], reverse=True)

        denom_best_score = {}
        best_ref_name = None
        best_inliers = 0
        best_denom = None
        best_score = 0.0
        best_is_coin = False
        best_valid_geom = False

        for good_cnt, ref, good in candidates[:4]:
            inliers = 0
            valid_geom = False
            if len(good) >= 8:
                src_pts = np.array([qkp[m.queryIdx].pt for m in good], dtype=np.float32).reshape(-1, 1, 2)
                dst_pts = np.array([ref["kp"][m.trainIdx].pt for m in good], dtype=np.float32).reshape(-1, 1, 2)
                M, mask = cv2.findHomography(src_pts, dst_pts, cv2.RANSAC, 5.5)
                if mask is not None:
                    inliers = int(mask.sum())
                    valid_geom = self._is_valid_homography(M, ref["shape"], q_gray.shape)

            color_corr = max(0.0, float(cv2.compareHist(q_hist, ref["hist"], cv2.HISTCMP_CORREL)))
            if not is_circular and color_corr < 0.12 and inliers < 18:
                continue
            geom_bonus = 1.25 if valid_geom else 0.75
            score = (inliers * 2.5 + good_cnt * 0.40) * (0.45 + 0.90 * color_corr) * geom_bonus
            d = ref["denom"]
            if score > denom_best_score.get(d, 0.0):
                denom_best_score[d] = score
            if score > best_score:
                best_score = score
                best_denom = d
                best_inliers = inliers
                best_ref_name = ref["name"]
                best_is_coin = ref["is_coin"]
                best_valid_geom = valid_geom

        min_inl = 5 if is_circular else 12
        if best_denom is None or best_inliers < min_inl or (not is_circular and not best_valid_geom):
            return None, 0.0, None, False

        sorted_scores = sorted(denom_best_score.values(), reverse=True)
        runner_up = sorted_scores[1] if len(sorted_scores) > 1 else 0.0
        margin = (best_score - runner_up) / max(1.0, best_score)

        if margin >= 0.14 or best_inliers >= (9 if is_circular else 20):
            conf = min(0.98, 0.78 + min(0.14, best_inliers * 0.008) + min(0.06, margin * 0.2))
            return best_denom, round(conf, 3), best_ref_name, best_is_coin

        return None, 0.0, None, False

    def _get_state(self, device_id: str):
        if device_id not in self._device_states:
            self._device_states[device_id] = {
                "belt_baseline": None,
                "conveyor_state": "BELT_CLEAR",  # BELT_CLEAR | SCANNING_NOTE | NOTE_LOCKED
                "vote_buffer": [],
                "scan_frames": 0,
                "exit_clear_streak": 0,
                "last_counted_denom": None,
                "last_serial": None,
                "last_counted_at": 0.0,
                "last_ocr_at": 0.0,
                "last_ocr_result": None,
                "locked_thumb": None,
            }
        return self._device_states[device_id]

    @staticmethod
    def _extract_roi(frame_bgr):
        resized = cv2.resize(frame_bgr, (480, 270), interpolation=cv2.INTER_AREA)
        h, w = resized.shape[:2]
        # Wide conveyor capture zone (92% width x 84% height)
        x1, y1 = int(w * 0.04), int(h * 0.08)
        x2, y2 = int(w * 0.96), int(h * 0.92)
        roi = resized[y1:y2, x1:x2]
        return resized, roi, (x1, y1, x2, y2)

    def calibrate_belt(self, frame_bgr, device_id: str = "default"):
        with self._lock:
            _, roi, _ = self._extract_roi(frame_bgr)
            blurred = cv2.GaussianBlur(roi, (7, 7), 0)
            state = self._get_state(device_id)
            state["belt_baseline"] = blurred
            state["conveyor_state"] = "BELT_CLEAR"
            state["vote_buffer"] = []
            state["scan_frames"] = 0
            state["exit_clear_streak"] = 0
            return True

    def reset_belt(self, device_id: str = "default"):
        with self._lock:
            state = self._get_state(device_id)
            state["belt_baseline"] = None
            state["conveyor_state"] = "BELT_CLEAR"
            state["vote_buffer"] = []
            state["scan_frames"] = 0
            state["exit_clear_streak"] = 0
            return True

    @staticmethod
    def _white_patch_normalize(bgr_pixels, gray_pixels):
        """
        Normalizes room bulb color cast gently using strictly neutral bright watermark pixels
        (tight chroma <= 28 and narrow per-channel bounds so grey Rs.500 notes are never tinted).
        """
        if len(gray_pixels) < 80:
            return bgr_pixels
        thresh = np.percentile(gray_pixels, 82)
        chroma = np.max(bgr_pixels, axis=1).astype(np.int16) - np.min(bgr_pixels, axis=1).astype(np.int16)
        bright = bgr_pixels[(gray_pixels >= thresh) & (chroma <= 28)]
        if len(bright) < 30:
            return bgr_pixels
        wp = np.median(bright, axis=0)
        if np.mean(wp) < 120.0:
            return bgr_pixels
        scale = 232.0 / np.maximum(wp, 80.0)
        # Narrow relative channel shift so warm/cool bulbs don't turn grey notes lavender/cyan
        mean_scale = float(np.mean(scale))
        scale = np.clip(scale, mean_scale * 0.88, mean_scale * 1.12)
        scale = np.clip(scale, 0.85, 1.65)
        norm = np.clip(bgr_pixels.astype(np.float32) * scale, 0, 255).astype(np.uint8)
        return norm

    def analyze_image_raw(
        self,
        frame_bgr,
        belt_baseline=None,
        use_ocr: bool = False,
        allow_closeup_fallback: bool = False,
        run_ref_match: bool = True,
    ):
        """
        Fast (~5-12ms) OpenCV contour + White-Patch Normalized HSV/LAB banknote classifier.
        """
        resized, roi, (rx1, ry1, rx2, ry2) = self._extract_roi(frame_bgr)
        roi_h, roi_w = roi.shape[:2]
        roi_area = float(roi_h * roi_w)

        roi_blur = cv2.GaussianBlur(roi, (5, 5), 0)
        roi_gray = cv2.cvtColor(roi_blur, cv2.COLOR_BGR2GRAY)

        # 1. Foreground segmentation
        if belt_baseline is not None and belt_baseline.shape == roi_blur.shape:
            diff = cv2.absdiff(roi_blur, belt_baseline)
            diff_max = np.max(diff, axis=2)
            _, fg_mask = cv2.threshold(diff_max, 24, 255, cv2.THRESH_BINARY)
        else:
            top_strip = resized[2:16, rx1:rx2]
            bot_strip = resized[-16:-2, rx1:rx2]
            margin_pixels = np.vstack([top_strip.reshape(-1, 3), bot_strip.reshape(-1, 3)])
            bg_median = np.median(margin_pixels, axis=0).astype(np.uint8)
            bg_img = np.full_like(roi_blur, bg_median)
            diff = cv2.absdiff(roi_blur, bg_img)
            diff_max = np.max(diff, axis=2)
            _, fg_mask = cv2.threshold(diff_max, 28, 255, cv2.THRESH_BINARY)

        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
        fg_mask = cv2.morphologyEx(fg_mask, cv2.MORPH_CLOSE, kernel, iterations=2)
        fg_mask = cv2.morphologyEx(fg_mask, cv2.MORPH_OPEN, kernel, iterations=1)

        # 2. Largest foreground contour across wide capture zone
        contours, _ = cv2.findContours(fg_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        best_cnt = None
        area_ratio = 0.0
        bbox = None
        roi_crop_bbox = (0, 0, roi_w, roi_h)

        is_coin_candidate = False
        if contours:
            best_cnt = max(contours, key=cv2.contourArea)
            cnt_area = cv2.contourArea(best_cnt)
            area_ratio = cnt_area / roi_area
            bx, by, bw, bh = cv2.boundingRect(best_cnt)
            bbox = (rx1 + bx, ry1 + by, bw, bh)
            roi_crop_bbox = (bx, by, bw, bh)
            perim = cv2.arcLength(best_cnt, True)
            circularity = (4.0 * np.pi * cnt_area / (perim * perim)) if perim > 0 else 0.0
            aspect = min(bw, bh) / max(1.0, float(max(bw, bh)))
            is_coin_candidate = (0.015 <= area_ratio <= 0.45) and (circularity >= 0.58) and (aspect >= 0.68)

        # 3. Canny print density + Currency paper/coin luminance & engraving structure gate
        edges = cv2.Canny(roi_gray, 55, 150)
        if best_cnt is not None and (area_ratio >= 0.08 or is_coin_candidate):
            bx, by, bw, bh = roi_crop_bbox
            sub_edges = edges[by:by + bh, bx:bx + bw]
            sub_gray = roi_gray[by:by + bh, bx:bx + bw]
            edge_density = float(np.mean(sub_edges > 0)) if sub_edges.size else 0.0
            median_lum = float(np.median(sub_gray)) if sub_gray.size else 0.0
            bright_ratio = float(np.mean(sub_gray >= 100)) if sub_gray.size else 0.0
            dark_ink_ratio = float(np.mean(sub_gray <= 125)) if sub_gray.size else 0.0
        else:
            edge_density = float(np.mean(edges > 0))
            median_lum = float(np.median(roi_gray))
            bright_ratio = float(np.mean(roi_gray >= 100))
            dark_ink_ratio = float(np.mean(roi_gray <= 125))

        # Banknotes have bright cotton paper (median>=85) AND printed dark engraving (dark_ink>=2.5%)
        has_paper_structure = (median_lum >= 85.0 and bright_ratio >= 0.35 and dark_ink_ratio >= 0.025)
        bounded_fg = (0.08 <= area_ratio <= 0.98) if belt_baseline is None else (area_ratio >= 0.08)
        coin_present = is_coin_candidate and (edge_density >= 0.020) and (median_lum >= 65.0)
        note_present = (bounded_fg and (edge_density >= 0.022) and has_paper_structure) or coin_present

        # HoughCircles coin fallback when small metallic coin wasn't segmented by contour threshold
        if not note_present:
            circles = cv2.HoughCircles(
                cv2.GaussianBlur(roi_gray, (7, 7), 1.5),
                cv2.HOUGH_GRADIENT,
                dp=1.2,
                minDist=50,
                param1=80,
                param2=28,
                minRadius=14,
                maxRadius=115,
            )
            if circles is not None and len(circles[0]) > 0:
                cx, cy, cr = [int(round(v)) for v in circles[0][0]]
                pad = int(cr * 1.2)
                bx = max(0, cx - pad)
                by = max(0, cy - pad)
                bw = min(roi_w - bx, pad * 2)
                bh = min(roi_h - by, pad * 2)
                if bw >= 28 and bh >= 28:
                    c_edges = edges[by:by + bh, bx:bx + bw]
                    c_gray = roi_gray[by:by + bh, bx:bx + bw]
                    c_ed = float(np.mean(c_edges > 0)) if c_edges.size else 0.0
                    c_lum = float(np.median(c_gray)) if c_gray.size else 0.0
                    if c_ed >= 0.020 and c_lum >= 55.0:
                        is_coin_candidate = True
                        note_present = True
                        edge_density = c_ed
                        area_ratio = (np.pi * cr * cr) / roi_area
                        bbox = (rx1 + bx, ry1 + by, bw, bh)
                        roi_crop_bbox = (bx, by, bw, bh)
                        best_cnt = None

        if not note_present and (allow_closeup_fallback or belt_baseline is None) and edge_density >= 0.028 and has_paper_structure:
            p10, p90 = np.percentile(roi_gray, [10, 90])
            if (p90 - p10) >= 32:
                note_present = True
                fg_mask[:] = 255
                area_ratio = 0.85
                bbox = (rx1, ry1, roi_w, roi_h)
                roi_crop_bbox = (0, 0, roi_w, roi_h)
                best_cnt = None

        if not note_present:
            return {
                "note_present": False,
                "is_exit_clear": True,
                "denomination": None,
                "name": None,
                "confidence": 0.0,
                "detection_source": None,
                "serial_snippet": None,
                "fg_pct": round(area_ratio * 100, 1),
                "edge_pct": round(edge_density * 100, 1),
                "bbox": None,
                "resized": resized,
                "roi_rect": (rx1, ry1, rx2, ry2),
                "status_text": "Belt Clear - Ready" if belt_baseline is not None else "Ready - Pass Notes Across Belt",
            }

        # 4. Fast White-Patch Normalized HSV + LAB Classification (<4ms!)
        vote_mask = np.zeros((roi_h, roi_w), dtype=np.uint8)
        if best_cnt is not None:
            cv2.drawContours(vote_mask, [best_cnt], -1, 255, thickness=cv2.FILLED)
        else:
            vote_mask[:, :] = 255

        valid_pts = vote_mask > 0
        bgr_pts = roi_blur[valid_pts]
        gray_pts = roi_gray[valid_pts]

        if len(bgr_pts) < 80:
            return {
                "note_present": False,
                "is_exit_clear": True,
                "denomination": None,
                "name": None,
                "confidence": 0.0,
                "detection_source": None,
                "serial_snippet": None,
                "fg_pct": round(area_ratio * 100, 1),
                "edge_pct": round(edge_density * 100, 1),
                "bbox": bbox,
                "resized": resized,
                "roi_rect": (rx1, ry1, rx2, ry2),
                "status_text": "Scanning Note...",
            }

        # White-Patch illumination normalization eliminates room bulb orange/yellow shift!
        wb_bgr = self._white_patch_normalize(bgr_pts, gray_pts)
        wb_strip = wb_bgr.reshape(1, -1, 3)
        hsv_pts = cv2.cvtColor(wb_strip, cv2.COLOR_BGR2HSV)[0]
        lab_pts = cv2.cvtColor(wb_strip, cv2.COLOR_BGR2LAB)[0]

        H = hsv_pts[:, 0].astype(np.int32)
        S = hsv_pts[:, 1].astype(np.int32)
        V = hsv_pts[:, 2].astype(np.int32)
        L = lab_pts[:, 0].astype(np.int32)
        A = lab_pts[:, 1].astype(np.int32)
        B = lab_pts[:, 2].astype(np.int32)

        # Keep meaningful ink/paper pixels (exclude deep shadows & clipped pure white watermark)
        ink_valid = (V >= 45) & ~((V >= 228) & (S <= 16))
        H, S, V = H[ink_valid], S[ink_valid], V[ink_valid]
        L, A, B = L[ink_valid], A[ink_valid], B[ink_valid]

        total_ink = max(1, len(H))
        p75_s = float(np.percentile(S, 75)) if len(S) else 0.0

        # Calibrated White-Balanced Indian Banknote Signatures (tighter LAB+HSV separation):
        # ₹100 (Lavender / Violet — require true violet chroma, never low-sat grey!)
        m100 = (H >= 118) & (H <= 162) & (S >= 28) & (V >= 65) & (A >= 130) & (B <= 123)
        # ₹200 (Bright Saffron / Golden Yellow — strongly saturated warm yellow)
        m200 = (H >= 14) & (H <= 27) & (S >= 58) & (V >= 95) & (B >= 146)
        # ₹20 (Greenish Yellow / Lime Olive)
        m20 = (H >= 30) & (H <= 65) & (S >= 45) & (V >= 68) & (A <= 124) & (B >= 136)
        # ₹50 (Fluorescent Cyan / Blue — vivid cyan ink, never grey)
        m50 = (H >= 88) & (H <= 106) & (S >= 48) & (V >= 70) & (A <= 126) & (B <= 123)
        # ₹10 (Chocolate Brown / Copper Ochre — darker warm terracotta)
        m10 = (((H >= 2) & (H <= 13)) | (H >= 166)) & (S >= 46) & (V >= 42) & (V <= 170) & (A >= 133) & (B >= 132)
        # ₹500 (Stone Grey — low chroma neutral/olive grey + printed engraving)
        m500 = (S <= 34) & (V >= 65) & (V <= 215) & (np.abs(A - 128) <= 7) & (np.abs(B - 128) <= 9)

        votes = {
            100: float(np.sum(m100)) * (1.05 if p75_s >= 32 else 0.35),
            200: float(np.sum(m200)) * (1.15 if p75_s >= 48 else 0.35),
            20:  float(np.sum(m20)) * (1.10 if p75_s >= 40 else 0.35),
            50:  float(np.sum(m50)) * (1.05 if p75_s >= 42 else 0.35),
            10:  float(np.sum(m10)) * (1.10 if p75_s >= 44 else 0.35),
        }
        grey_count = float(np.sum(m500))
        chrom_total = sum(votes.values())
        best_chrom_denom = max(votes, key=lambda k: votes[k])
        best_chrom_votes = votes[best_chrom_denom]

        chrom_share = best_chrom_votes / total_ink
        grey_share = grey_count / total_ink

        winner_denom = None
        confidence = 0.0
        det_source = "OPENCV_WB_COLOR"
        serial_found = None

        # Compare Stone Grey (₹500) directly against chromatic candidates instead of letting small tints win
        if grey_share >= 0.42 and chrom_share < 0.24 and p75_s <= 48 and edge_density >= 0.03:
            winner_denom = 500
            confidence = 0.66 if _OCR_ENGINE is not None else min(0.88, 0.68 + grey_share * 0.20)
        elif chrom_share >= 0.18 and (best_chrom_votes / max(1.0, chrom_total)) >= 0.42:
            winner_denom = best_chrom_denom
            purity = best_chrom_votes / max(1.0, chrom_total)
            if _OCR_ENGINE is not None:
                # Cap color-only confidence < 0.72 so RapidOCR always verifies when available
                confidence = min(0.69, 0.48 + purity * 0.22)
            elif purity >= 0.72:
                confidence = min(0.92, 0.68 + purity * 0.20 + min(0.08, edge_density * 0.8))
            else:
                confidence = min(0.68, 0.48 + purity * 0.25)
        elif grey_share >= 0.34 and edge_density >= 0.035:
            winner_denom = 500
            confidence = 0.65 if _OCR_ENGINE is not None else min(0.86, 0.66 + grey_share * 0.20)

        # 5. Match against Old & New Indian banknote/coin reference images (SIFT + Convex Homography + HSV)
        orig_h, orig_w = frame_bgr.shape[:2]
        sx, sy = orig_w / 480.0, orig_h / 270.0
        bx, by, bw, bh = bbox if bbox else (rx1, ry1, roi_w, roi_h)
        ox1 = max(0, int((bx - 14) * sx))
        oy1 = max(0, int((by - 14) * sy))
        ox2 = min(orig_w, int((bx + bw + 14) * sx))
        oy2 = min(orig_h, int((by + bh + 14) * sy))
        highres_crop = frame_bgr[oy1:oy2, ox1:ox2]

        matched_is_coin = False
        if run_ref_match and self._yolo is not None and not is_coin_candidate:
            yolo_d, yolo_c, yolo_box = self._run_rupeescan_yolo(frame_bgr, conf_thresh=0.45)
            if yolo_d is not None and yolo_c >= 0.55:
                winner_denom = yolo_d
                confidence = yolo_c
                det_source = "RUPEESCAN_YOLO"
                if yolo_box is not None:
                    bbox = yolo_box

        if run_ref_match and det_source != "RUPEESCAN_YOLO":
            ref_denom, ref_conf, _, matched_is_coin = self._match_reference_notes(highres_crop, is_circular=is_coin_candidate)
            if ref_denom is None and area_ratio < 0.70 and not is_coin_candidate:
                fx1, fy1, fx2, fy2 = int(rx1 * sx), int(ry1 * sy), int(rx2 * sx), int(ry2 * sy)
                ref_denom, ref_conf, _, matched_is_coin = self._match_reference_notes(frame_bgr[fy1:fy2, fx1:fx2], is_circular=False)

            if ref_denom is not None and ref_conf >= 0.78:
                winner_denom = ref_denom
                confidence = ref_conf
                det_source = "OPENCV_REF_MATCH"

        # 6. Run RapidOCR when requested and reference match is absent or borderline
        if use_ocr and _OCR_ENGINE is not None and (det_source != "OPENCV_REF_MATCH" or confidence < 0.86):
            ocr_denom, ocr_conf, has_curr, serial_found = run_ocr_on_note(highres_crop, allow_single_digit=is_coin_candidate)

            if ocr_denom is None and highres_crop.size > 0 and self._allow_180_pass:
                if bh > bw * 1.05:
                    rot_candidates = (cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE, cv2.ROTATE_180)
                else:
                    rot_candidates = (cv2.ROTATE_180, cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE)
                for rot_code in rot_candidates:
                    rotated = cv2.rotate(highres_crop, rot_code)
                    ocr_denom, ocr_conf, has_curr2, serial_found2 = run_ocr_on_note(rotated, allow_single_digit=is_coin_candidate)
                    has_curr = has_curr or has_curr2
                    serial_found = serial_found or serial_found2
                    if ocr_denom is not None:
                        break

            # If tight contour crop clipped corner numerals, try full ROI once
            if ocr_denom is None and area_ratio < 0.70 and not is_coin_candidate:
                fx1, fy1, fx2, fy2 = int(rx1 * sx), int(ry1 * sy), int(rx2 * sx), int(ry2 * sy)
                full_roi = frame_bgr[fy1:fy2, fx1:fx2]
                ocr_denom, ocr_conf, has_curr3, serial_found3 = run_ocr_on_note(full_roi, allow_single_digit=False)
                has_curr = has_curr or has_curr3
                serial_found = serial_found or serial_found3

            if ocr_denom is not None:
                # Prevent random non-currency photos (e.g. calendars/shirts) from locking on OCR alone without RBI/RUPEE words or color match
                # (Verified circular coins are allowed to confirm via coin OCR numerals 1,2,5,10,20 directly)
                color_agrees = (winner_denom == ocr_denom)
                if is_coin_candidate and ocr_denom in {1, 2, 5, 10, 20}:
                    ocr_conf = max(ocr_conf, 0.80)
                elif not has_curr and not color_agrees and det_source != "OPENCV_REF_MATCH":
                    ocr_conf = min(ocr_conf, 0.62)
                elif ocr_denom in {10, 20, 50} and not has_curr and winner_denom is not None and winner_denom != ocr_denom:
                    ocr_conf = min(ocr_conf, 0.64)
                if det_source != "OPENCV_REF_MATCH" or ocr_denom == winner_denom or (has_curr and ocr_conf >= 0.88):
                    winner_denom = ocr_denom
                    confidence = max(confidence, ocr_conf) if ocr_denom == winner_denom else ocr_conf
                    det_source = "OPENCV_OCR"

        is_coin_final = bool(matched_is_coin or is_coin_candidate or (winner_denom in {1, 2, 5}))
        currency_type = "coin" if is_coin_final else "note"
        spec = BANKNOTE_SPECS.get(winner_denom) if winner_denom else None
        display_name = (f"₹{winner_denom} Coin" if is_coin_final else spec["name"]) if (spec and winner_denom) else None

        return {
            "note_present": True,
            "is_exit_clear": False,
            "denomination": winner_denom,
            "currency_type": currency_type if winner_denom else None,
            "name": display_name,
            "color_hex": spec["color_hex"] if spec else "#f59e0b",
            "confidence": round(confidence, 3),
            "detection_source": det_source if spec else None,
            "serial_snippet": serial_found,
            "fg_pct": round(area_ratio * 100, 1),
            "edge_pct": round(edge_density * 100, 1),
            "bbox": bbox,
            "resized": resized,
            "roi_rect": (rx1, ry1, rx2, ry2),
            "status_text": f"{display_name} ({round(confidence * 100)}%)" if display_name else "Reading Currency on Belt...",
        }

    def process_conveyor_frame(self, frame_bgr, device_id: str = "default", mode: str = "conveyor"):
        """
        High-speed (<15ms/frame) Conveyor Belt Exit-Gate State Machine.
        Locks & counts in 2 fast frames (~60-120ms total) using White-Patch Normalized OpenCV,
        only invoking OCR if confidence is borderline!
        """
        with self._lock:
            state = self._get_state(device_id)
            c_state = state["conveyor_state"]

            # Fast (<5ms) foreground check first; only run SIFT reference match when actively scanning or previewing
            res = self.analyze_image_raw(
                frame_bgr,
                belt_baseline=state["belt_baseline"],
                use_ocr=False,
                allow_closeup_fallback=False,
                run_ref_match=(c_state == "SCANNING_NOTE" or mode != "conveyor"),
            )

            new_deposit = None

            if mode == "conveyor":
                if c_state == "BELT_CLEAR":
                    state["last_ocr_result"] = None
                    # Auto-calibrate on first empty background frame, OR start scanning immediately if YOLO sees a note
                    if state["belt_baseline"] is None and not res["note_present"]:
                        yolo_d, yolo_c, yolo_box = (
                            self._run_rupeescan_yolo(frame_bgr, conf_thresh=0.48)
                            if self._yolo is not None
                            else (None, 0.0, None)
                        )
                        if yolo_d is not None and yolo_c >= 0.50:
                            res["note_present"] = True
                            res["denomination"] = yolo_d
                            res["confidence"] = yolo_c
                            res["detection_source"] = "RUPEESCAN_YOLO"
                            if yolo_box is not None:
                                res["bbox"] = yolo_box
                        else:
                            _, roi_auto, _ = self._extract_roi(frame_bgr)
                            state["belt_baseline"] = cv2.GaussianBlur(roi_auto, (7, 7), 0)

                    if res["note_present"]:
                        state["conveyor_state"] = "SCANNING_NOTE"
                        state["vote_buffer"] = []
                        state["scan_frames"] = 1
                        if res["detection_source"] == "RUPEESCAN_YOLO" and res["denomination"] and res["confidence"] >= 0.55:
                            state["vote_buffer"].append((res["denomination"], res["confidence"]))
                        elif res["detection_source"] == "OPENCV_REF_MATCH" and res["denomination"] and res["confidence"] >= 0.78:
                            state["vote_buffer"].append((res["denomination"], res["confidence"]))
                        elif _OCR_ENGINE is None and res["denomination"] and res["confidence"] >= 0.72:
                            state["vote_buffer"] = [(res["denomination"], res["confidence"])]

                elif c_state == "SCANNING_NOTE":
                    if not res["note_present"]:
                        state["conveyor_state"] = "BELT_CLEAR"
                        state["vote_buffer"] = []
                        state["scan_frames"] = 0
                        state["last_ocr_result"] = None
                    else:
                        state["scan_frames"] += 1
                        if res["detection_source"] == "RUPEESCAN_YOLO" and res["denomination"] and res["confidence"] >= 0.55:
                            # Lock in ~140-220ms (1/4th second): 2 votes if conf>=0.72, else 1 vote (locks on Frame 2!)
                            weight_votes = 2 if res["confidence"] >= 0.72 else 1
                            for _ in range(weight_votes):
                                state["vote_buffer"].append((res["denomination"], res["confidence"]))
                        elif res["detection_source"] == "OPENCV_REF_MATCH" and res["denomination"] and res["confidence"] >= 0.78:
                            weight_votes = 2 if res["confidence"] >= 0.82 else 1
                            for _ in range(weight_votes):
                                state["vote_buffer"].append((res["denomination"], res["confidence"]))
                        elif _OCR_ENGINE is not None:
                            # Fallback/disambiguate with RapidOCR when YOLO & reference match are uncertain
                            now = time.time()
                            if state["scan_frames"] >= 2 and (now - state["last_ocr_at"]) >= 0.25:
                                res_ocr = self.analyze_image_raw(
                                    frame_bgr,
                                    belt_baseline=state["belt_baseline"],
                                    use_ocr=True,
                                    allow_closeup_fallback=False
                                )
                                state["last_ocr_at"] = time.time()
                                res = res_ocr
                                if res_ocr["detection_source"] in {"OPENCV_OCR", "OPENCV_REF_MATCH", "RUPEESCAN_YOLO"} and res_ocr["denomination"] and res_ocr["confidence"] >= 0.75:
                                    state["last_ocr_result"] = (
                                        res_ocr["denomination"],
                                        res_ocr["confidence"],
                                        res_ocr.get("serial_snippet"),
                                    )
                                    weight_votes = 2 if res_ocr["confidence"] >= 0.85 else 1
                                    for _ in range(weight_votes):
                                        state["vote_buffer"].append((res_ocr["denomination"], res_ocr["confidence"]))
                                    if res_ocr.get("serial_snippet"):
                                        state["last_serial"] = res_ocr["serial_snippet"]
                        elif res["denomination"] and res["confidence"] >= 0.72:
                            state["vote_buffer"].append((res["denomination"], res["confidence"]))

                        # Auto-refresh stale belt_baseline if camera moved/shook and no currency matched after 5 frames (eliminates manual Re-Calibrate!)
                        if not state["vote_buffer"] and state["scan_frames"] >= 5:
                            _, roi_auto, _ = self._extract_roi(frame_bgr)
                            state["belt_baseline"] = cv2.GaussianBlur(roi_auto, (7, 7), 0)
                            state["conveyor_state"] = "BELT_CLEAR"
                            state["scan_frames"] = 0
                            state["last_ocr_result"] = None

                        counts = {}
                        scores = {}
                        for d, sc in state["vote_buffer"]:
                            counts[d] = counts.get(d, 0) + 1
                            scores[d] = scores.get(d, 0.0) + sc

                        if counts:
                            winner = max(counts, key=lambda k: counts[k])
                            if counts[winner] >= 2:
                                avg_conf = scores[winner] / counts[winner]
                                state["conveyor_state"] = "NOTE_LOCKED"
                                state["vote_buffer"] = []
                                state["scan_frames"] = 0
                                state["exit_clear_streak"] = 0
                                state["last_counted_denom"] = winner
                                state["last_counted_at"] = time.time()
                                rx1, ry1, rx2, ry2 = res["roi_rect"]
                                roi_crop = res["resized"][ry1:ry2, rx1:rx2]
                                state["locked_thumb"] = cv2.resize(
                                    cv2.cvtColor(roi_crop, cv2.COLOR_BGR2GRAY),
                                    (64, 36),
                                    interpolation=cv2.INTER_AREA
                                )

                                spec = BANKNOTE_SPECS[winner]
                                ctype = res.get("currency_type") or ("coin" if winner in {1, 2, 5} else "note")
                                cname = f"₹{winner} Coin" if ctype == "coin" else spec["name"]
                                new_deposit = {
                                    "denomination": winner,
                                    "currency_type": ctype,
                                    "name": cname,
                                    "color_hex": spec["color_hex"],
                                    "confidence": round(max(0.88, avg_conf), 2),
                                    "serial_snippet": state["last_serial"],
                                    "scan_token": f"CV_{int(time.time() * 1000)}_{winner}",
                                }

                elif c_state == "NOTE_LOCKED":
                    # Unlock when belt clears, OR note/coin changed (>=0.9s), OR YOLO confirms note left frame
                    elapsed = time.time() - state["last_counted_at"]
                    bx, by, bw, bh = res["bbox"] if res.get("bbox") else res["roi_rect"]
                    if not res.get("bbox"):
                        rx1, ry1, rx2, ry2 = res["roi_rect"]
                        bx, by, bw, bh = rx1, ry1, rx2 - rx1, ry2 - ry1
                    rx1, ry1, rx2, ry2 = res["roi_rect"]
                    roi_crop = res["resized"][ry1:ry2, rx1:rx2]
                    curr_thumb = cv2.resize(
                        cv2.cvtColor(roi_crop, cv2.COLOR_BGR2GRAY),
                        (64, 36),
                        interpolation=cv2.INTER_AREA
                    )
                    pct_changed = 0.0
                    if state["locked_thumb"] is not None:
                        diff_mask = cv2.absdiff(curr_thumb, state["locked_thumb"]) >= 18
                        roi_area = max(1.0, float((rx2 - rx1) * (ry2 - ry1)))
                        note_frac = min(1.0, max(0.15, float(bw * bh) / roi_area))
                        pct_changed = float(np.mean(diff_mask)) / note_frac

                    swapped_note = elapsed >= 0.9 and pct_changed >= 0.14
                    yolo_cleared = False
                    if not swapped_note and not res["is_exit_clear"] and elapsed >= 1.2 and self._yolo is not None:
                        yd, yc, _ = self._run_rupeescan_yolo(frame_bgr, conf_thresh=0.45)
                        if yd != state["last_counted_denom"] or yc < 0.45:
                            yolo_cleared = True

                    if res["is_exit_clear"] or swapped_note or yolo_cleared:
                        state["exit_clear_streak"] += 1
                        if swapped_note or yolo_cleared or state["exit_clear_streak"] >= 2:
                            state["conveyor_state"] = "BELT_CLEAR"
                            state["vote_buffer"] = []
                            state["scan_frames"] = 0
                            state["exit_clear_streak"] = 0
                            state["last_counted_denom"] = None
                            state["last_serial"] = None
                            state["last_ocr_result"] = None
                            state["locked_thumb"] = None
                            if res["is_exit_clear"] or yolo_cleared:
                                _, roi_auto, _ = self._extract_roi(frame_bgr)
                                state["belt_baseline"] = cv2.GaussianBlur(roi_auto, (7, 7), 0)
                    else:
                        state["exit_clear_streak"] = 0
            else:
                # Preview mode: periodically verify note with RapidOCR and reuse recent OCR reading cleanly
                if res["note_present"] and _OCR_ENGINE is not None:
                    now = time.time()
                    if (now - state["last_ocr_at"]) >= 0.65:
                        res_ocr = self.analyze_image_raw(
                            frame_bgr,
                            belt_baseline=state["belt_baseline"],
                            use_ocr=True,
                            allow_closeup_fallback=True
                        )
                        state["last_ocr_at"] = time.time()
                        res = res_ocr
                        if res_ocr["detection_source"] == "OPENCV_OCR" and res_ocr["denomination"]:
                            state["last_ocr_result"] = (
                                res_ocr["denomination"],
                                res_ocr["confidence"],
                                res_ocr.get("serial_snippet"),
                            )
                    elif state["last_ocr_result"] is not None:
                        ocr_d, ocr_c, ocr_s = state["last_ocr_result"]
                        spec = BANKNOTE_SPECS.get(ocr_d)
                        if spec:
                            res["denomination"] = ocr_d
                            res["name"] = spec["name"]
                            res["color_hex"] = spec["color_hex"]
                            res["confidence"] = ocr_c
                            res["detection_source"] = "OPENCV_OCR"
                            res["serial_snippet"] = ocr_s
                            res["status_text"] = f"{spec['name']} ({round(ocr_c * 100)}%)"
                elif not res["note_present"]:
                    state["last_ocr_result"] = None

            res["conveyor_state"] = state["conveyor_state"]
            res["belt_calibrated"] = state["belt_baseline"] is not None
            res["last_counted_denom"] = state["last_counted_denom"]
            res["new_deposit"] = new_deposit
            return res

    @staticmethod
    def draw_hud(analysis_result):
        frame = analysis_result["resized"].copy()
        rx1, ry1, rx2, ry2 = analysis_result["roi_rect"]
        c_state = analysis_result.get("conveyor_state", "BELT_CLEAR")
        denom = analysis_result.get("denomination")

        gate_color = (16, 185, 129) if c_state == "NOTE_LOCKED" else (245, 158, 11)
        if denom and denom in BANKNOTE_SPECS and c_state != "NOTE_LOCKED":
            bgr_val = BANKNOTE_SPECS[denom]["bgr"]
            if isinstance(bgr_val, tuple):
                gate_color = bgr_val

        cv2.rectangle(frame, (rx1, ry1), (rx2, ry2), gate_color, 2)

        if analysis_result.get("bbox"):
            bx, by, bw, bh = analysis_result["bbox"]
            cv2.rectangle(frame, (bx, by), (bx + bw, by + bh), (0, 255, 140), 2)

        cv2.rectangle(frame, (0, 0), (480, 34), (15, 23, 42), -1)
        label = analysis_result.get("status_text", "Scanning...")
        if c_state == "NOTE_LOCKED" and analysis_result.get("last_counted_denom"):
            label = f"COUNTED Rs.{analysis_result['last_counted_denom']} ONCE - WAIT BELT EXIT"
        cv2.putText(frame, label, (10, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (255, 255, 255), 1, cv2.LINE_AA)

        return frame
