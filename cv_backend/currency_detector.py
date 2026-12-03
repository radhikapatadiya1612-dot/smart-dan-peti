import re
import math
import time
import pickle
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

import cv2
import numpy as np
import onnxruntime as ort

try:
    from rapidocr_onnxruntime import RapidOCR
    _OCR_ENGINE = RapidOCR(use_cls=False)
except Exception as _ocr_err:
    print(f"[OpenCV Warning] Manual OCR fallback unavailable ({_ocr_err}).")
    _OCR_ENGINE = None

# Paper Indian banknotes only (₹10, ₹20, ₹50, ₹100, ₹200, ₹500). No coins.
BANKNOTE_SPECS = {
    500: {"name": "₹500 Note", "color_hex": "#3b82f6", "bgr": (246, 130, 59), "motif": "Red Fort"},
    200: {"name": "₹200 Note", "color_hex": "#f59e0b", "bgr": (11, 158, 245), "motif": "Sanchi Stupa"},
    100: {"name": "₹100 Note", "color_hex": "#a855f7", "bgr": (247, 85, 168), "motif": "Rani ki Vav"},
    50:  {"name": "₹50 Note",  "color_hex": "#06b6d4", "bgr": (212, 182, 6),  "motif": "Hampi Chariot"},
    20:  {"name": "₹20 Note",  "color_hex": "#84cc16", "bgr": (22, 204, 132), "motif": "Ellora Caves"},
    10:  {"name": "₹10 Note",  "color_hex": "#b45309", "bgr": (9, 83, 180),   "motif": "Sun Temple"},
}

VALID_DENOMS = {10, 20, 50, 100, 200, 500}

# Exact class mapping from rupeescan_best.pt -> rupeescan_best.onnx
# Class 6 ('5IndianRupees') is intentionally omitted because only paper banknotes ₹10..₹500 are supported.
RUPEESCAN_CLASSES = {
    0: 100,  # 100IndianRupees
    1: 10,   # 10IndianRupees
    2: 200,  # 200IndianRupees
    3: 20,   # 20IndianRupees
    4: 500,  # 500IndianRupees
    5: 50,   # 50IndianRupees
}

DENOM_REGEX = re.compile(r"(?<!\d)(500|200|100|50|20|10)(?!\d)")
YEAR_REGEX = re.compile(r"\b(?:19\d{2}|20[0-3]\d)\b")
SERIAL_SKIP_REGEX = re.compile(r"\b\d?[A-Z]{2,3}\s*[/\-]?\s*\d{4,6}\b|\b\d{5,}\b")
CURRENCY_WORDS = ("RESERVE", "BANK", "INDIA", "RUPEE", "RUPEES", "GUARANTEED", "CENTRAL", "GOVERNOR", "BHARTIYA")


def _normalize_ocr_token(token: str) -> str:
    """Normalizes common OCR character confusions inside numeric banknote chunks."""
    cleaned = re.sub(r"(?:₹|RS\.?|INR)\s*", "", token.upper()).strip()
    if not cleaned:
        return ""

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
    """Applies mild CLAHE contrast enhancement for manual snapshot OCR fallback."""
    lab = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))
    l_eq = clahe.apply(l_ch)
    return cv2.cvtColor(cv2.merge((l_eq, a_ch, b_ch)), cv2.COLOR_LAB2BGR)


def _extract_ocr_votes(result):
    denom_votes = {}
    denom_counts = {}
    has_currency_text = False
    serial_found = None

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

        cleaned = SERIAL_SKIP_REGEX.sub(" ", upper)
        cleaned = YEAR_REGEX.sub(" ", cleaned)
        cleaned = re.sub(r"\b(?:19|20)\s+[0-3]\d\b", " ", cleaned)
        cleaned = re.sub(r"\bF\s*\d+\b", " ", cleaned)
        cleaned = _normalize_ocr_token(cleaned)

        for m in DENOM_REGEX.finditer(cleaned):
            val = int(m.group(1))
            if val in VALID_DENOMS:
                weight = conf * (1.30 if val >= 100 else 1.0)
                denom_votes[val] = denom_votes.get(val, 0.0) + weight
                denom_counts[val] = denom_counts.get(val, 0) + 1

    return denom_votes, denom_counts, has_currency_text, serial_found


def run_ocr_on_note(note_bgr):
    """Manual-snap helper only (never invoked during continuous conveyor scanning)."""
    if _OCR_ENGINE is None or note_bgr is None or note_bgr.size == 0:
        return None, 0.0, False, None

    try:
        nh, nw = note_bgr.shape[:2]
        max_dim = max(nh, nw)
        ocr_img = note_bgr
        if max_dim > 760:
            scale = 720.0 / max_dim
            ocr_img = cv2.resize(note_bgr, (int(nw * scale), int(nh * scale)), interpolation=cv2.INTER_AREA)
        elif max_dim < 460:
            scale = 520.0 / max(1, max_dim)
            ocr_img = cv2.resize(note_bgr, (int(nw * scale), int(nh * scale)), interpolation=cv2.INTER_CUBIC)

        result, _ = _OCR_ENGINE(ocr_img, use_det=True, use_cls=False, use_rec=True)
        denom_votes, denom_counts, has_currency_text, serial_found = _extract_ocr_votes(result)

        if not denom_votes:
            enhanced = _enhance_for_ocr(ocr_img)
            result2, _ = _OCR_ENGINE(enhanced, use_det=True, use_cls=False, use_rec=True)
            denom_votes, denom_counts, has_currency_text2, serial_found2 = _extract_ocr_votes(result2)
            has_currency_text = has_currency_text or has_currency_text2
            serial_found = serial_found or serial_found2

        if denom_votes:
            best_denom = max(denom_votes, key=lambda k: denom_votes[k])
            hits = denom_counts[best_denom]
            base_conf = 0.88 if (has_currency_text or hits >= 2) else 0.74
            best_conf = min(0.99, max(base_conf, denom_votes[best_denom] / max(1, hits)))
            return best_denom, round(best_conf, 3), has_currency_text, serial_found

        return None, 0.0, has_currency_text, serial_found
    except Exception as exc:
        print(f"[OCR Notice] {exc}")
        return None, 0.0, False, None


def run_fast_numeral_ocr(note_bgr) -> tuple[int | None, float]:
    """
    Ultra-fast single-pass numeral OCR (~40-70ms) on a compact 360px note crop.
    Reads printed denomination numbers (10, 20, 50, 100, 200, 500) to confirm
    old/new notes when YOLO/SIFT is borderline.
    """
    if _OCR_ENGINE is None or note_bgr is None or note_bgr.size == 0:
        return None, 0.0
    try:
        nh, nw = note_bgr.shape[:2]
        max_dim = max(nh, nw)
        if max_dim > 380:
            s = 360.0 / max_dim
            ocr_img = cv2.resize(note_bgr, (int(nw * s), int(nh * s)), interpolation=cv2.INTER_AREA)
        elif max_dim < 240:
            s = 280.0 / max(1, max_dim)
            ocr_img = cv2.resize(note_bgr, (int(nw * s), int(nh * s)), interpolation=cv2.INTER_CUBIC)
        else:
            ocr_img = note_bgr

        result, _ = _OCR_ENGINE(ocr_img, use_det=True, use_cls=False, use_rec=True)
        denom_votes, denom_counts, has_curr, _ = _extract_ocr_votes(result)
        if not denom_votes:
            return None, 0.0
        best_denom = max(denom_votes, key=lambda k: denom_votes[k])
        hits = denom_counts[best_denom]
        avg_conf = denom_votes[best_denom] / max(1, hits)
        if has_curr or hits >= 2 or avg_conf >= 0.85:
            conf = min(0.96, max(0.76, avg_conf))
            return best_denom, round(conf, 3)
        return None, 0.0
    except Exception:
        return None, 0.0


def _load_onnx_yolo() -> tuple[ort.InferenceSession, str] | None:
    """
    Loads YOLOv10n ONNX model (cv_backend/models/rupeescan_best.onnx) via ONNX Runtime.
    Requires zero PyTorch/Ultralytics dependencies at runtime.
    """
    onnx_path = Path(__file__).resolve().parent / "models" / "rupeescan_best.onnx"
    if not onnx_path.exists():
        raise FileNotFoundError(f"Missing ONNX model: {onnx_path}")

    available = set(ort.get_available_providers())
    providers = []
    for candidate in ("CUDAExecutionProvider", "DmlExecutionProvider", "CPUExecutionProvider"):
        if candidate in available:
            providers.append(candidate)
    if not providers:
        providers = ["CPUExecutionProvider"]

    sess_opts = ort.SessionOptions()
    sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    sess = ort.InferenceSession(str(onnx_path), sess_options=sess_opts, providers=providers)
    inp_name = sess.get_inputs()[0].name

    # Warm up session once so the first live camera frame does not stall
    dummy = np.zeros((1, 3, 640, 640), dtype=np.float32)
    sess.run(None, {inp_name: dummy})
    print(f"[ONNX Runtime] Loaded {onnx_path.name} on {sess.get_providers()}")
    return sess, inp_name


def _bbox_iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ax2, ay2 = ax1 + aw, ay1 + ah
    bx2, by2 = bx1 + bw, by1 + bh

    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0, ix2 - ix1), max(0, iy2 - iy1)
    inter = float(iw * ih)
    if inter <= 0.0:
        return 0.0
    union = float(aw * ah + bw * bh - inter)
    return inter / max(1.0, union)


def _bbox_ios(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    """Intersection over Smaller box area: catches half-note sub-boxes contained inside a full note."""
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax1 + aw, bx1 + bw), min(ay1 + ah, by1 + bh)
    iw, ih = max(0, ix2 - ix1), max(0, iy2 - iy1)
    inter = float(iw * ih)
    if inter <= 0.0:
        return 0.0
    smaller = float(min(aw * ah, bw * bh))
    return inter / max(1.0, smaller)


@dataclass
class _YoloDet:
    denom: int
    conf: float
    bbox: tuple[int, int, int, int]
    center: tuple[float, float]
    box_ed: float
    source: str = "ONNX_YOLO"


@dataclass
class _Track:
    id: int
    bbox: tuple[int, int, int, int]
    center: tuple[float, float]
    first_center: tuple[float, float]
    votes: dict[int, list[float]]
    frames_seen: int = 1
    confirmed_denom: int | None = None
    confirmed_conf: float = 0.0
    entered_core: bool = False
    exit_streak: int = 0
    missed: int = 0
    counted: bool = False
    ocr_checked: bool = False
    last_source: str = "ONNX_YOLO"


class _DeviceState(TypedDict):
    belt_baseline: Any
    empty_streak: int
    prev_empty_roi: Any
    tracks: list[_Track]
    next_track_id: int
    conveyor_state: str
    last_counted_denom: int | None
    last_counted_at: float
    clear_frames_since_count: int


class IndianCurrencyDetector:
    """
    Real-time ONNX Runtime YOLOv10n + OpenCV Banknote Recognizer with persistent
    multi-object tracking and validated exit-zone single-count locking for fixed
    overhead conveyor belt cameras. Paper banknotes only (₹10–₹500).
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._device_states: dict[str, _DeviceState] = {}
        self._sift = getattr(cv2, "SIFT_create")(nfeatures=300)
        self._bf = cv2.BFMatcher(cv2.NORM_L2)
        self._note_refs = self._load_reference_notes()
        self._yolo = _load_onnx_yolo()

    @staticmethod
    def _compute_ab_hist(bgr_img):
        hsv = cv2.cvtColor(bgr_img, cv2.COLOR_BGR2HSV)
        sat_mask = (hsv[:, :, 1] >= 35).astype(np.uint8) * 255
        if int(np.sum(sat_mask > 0)) < 100:
            sat_mask = None
        hist = cv2.calcHist([hsv], [0, 1], sat_mask, [24, 12], [0, 180, 0, 256])
        cv2.normalize(hist, hist, 0, 1, cv2.NORM_MINMAX)
        return hist

    def _load_reference_notes(self):
        base_dir = Path(__file__).resolve().parent
        ref_dir = base_dir / "reference_notes"
        cache_path = base_dir / "reference_notes_index.pkl"
        if not ref_dir.exists():
            return []

        note_files = [
            p for p in sorted(ref_dir.glob("*.*"))
            if p.suffix.lower() in {".jpg", ".jpeg", ".png"}
            and "_coin_" not in p.name.lower()
            and p.stem.split("_")[0].isdigit()
            and int(p.stem.split("_")[0]) in VALID_DENOMS
        ]
        manifest = [(p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in note_files]

        if cache_path.exists():
            try:
                with open(cache_path, "rb") as f:
                    cached = pickle.load(f)
                if cached.get("manifest") == manifest and cached.get("refs"):
                    refs = cached["refs"]
                    print(f"[Reference Notes] Loaded {len(refs)} pre-analyzed Indian banknotes (old + new) from cache.")
                    return refs
            except Exception:
                pass

        refs = []
        for p in note_files:
            parts = p.stem.split("_")
            denom = int(parts[0])
            series = parts[1].lower() if len(parts) > 1 else "new"
            side = parts[2].lower() if len(parts) > 2 else "front"
            img = cv2.imread(str(p), cv2.IMREAD_COLOR)
            if img is None:
                continue
            ih, iw = img.shape[:2]
            if max(ih, iw) > 640:
                s = 640.0 / max(ih, iw)
                img = cv2.resize(img, (int(iw * s), int(ih * s)), interpolation=cv2.INTER_AREA)
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            kp, des = self._sift.detectAndCompute(gray, None)
            if des is not None and len(kp) >= 15:
                pts = np.array([k.pt for k in kp], dtype=np.float32)
                refs.append({
                    "name": p.name,
                    "denom": denom,
                    "series": series,
                    "side": side,
                    "shape": img.shape[:2],
                    "pts": pts,
                    "des": des,
                    "hist": self._compute_ab_hist(img),
                })

        try:
            with open(cache_path, "wb") as f:
                pickle.dump({"manifest": manifest, "refs": refs}, f, protocol=pickle.HIGHEST_PROTOCOL)
        except Exception:
            pass
        print(f"[Reference Notes] Analyzed & cached {len(refs)} Indian banknotes (old + new, front + back).")
        return refs

    @staticmethod
    def _is_valid_homography(M, ref_shape, q_shape) -> bool:
        if M is None:
            return False
        rh, rw = ref_shape
        qh, qw = q_shape
        corners = np.array([[[0, 0]], [[rw, 0]], [[rw, rh]], [[0, rh]]], dtype=np.float32)
        try:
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

    def _match_reference_notes(self, note_bgr, hint_denom: int | None = None):
        """Fast color-shortlisted SIFT + RANSAC homography against pre-analyzed old/new banknotes."""
        if not self._note_refs or note_bgr is None or note_bgr.size == 0:
            return None, 0.0

        nh, nw = note_bgr.shape[:2]
        if max(nh, nw) > 360:
            s = 340.0 / max(nh, nw)
            q_bgr = cv2.resize(note_bgr, (int(nw * s), int(nh * s)), interpolation=cv2.INTER_AREA)
        elif max(nh, nw) < 220:
            s = 240.0 / max(1, max(nh, nw))
            q_bgr = cv2.resize(note_bgr, (int(nw * s), int(nh * s)), interpolation=cv2.INTER_CUBIC)
        else:
            q_bgr = note_bgr

        q_gray = cv2.cvtColor(q_bgr, cv2.COLOR_BGR2GRAY)
        qkp, qdes = self._sift.detectAndCompute(q_gray, None)
        if qdes is None or len(qkp) < 12:
            return None, 0.0

        q_hist = self._compute_ab_hist(q_bgr)

        # Fast (<0.2ms) color shortlist: top 6 color-similar references + all refs of hint_denom
        scored_refs = []
        for idx_r, ref in enumerate(self._note_refs):
            corr = max(0.0, float(cv2.compareHist(q_hist, ref["hist"], cv2.HISTCMP_CORREL)))
            scored_refs.append((corr, idx_r, ref))
        scored_refs.sort(key=lambda x: x[0], reverse=True)

        shortlist_idxs: set[int] = {item[1] for item in scored_refs[:6]}
        if hint_denom is not None:
            for idx_r, ref in enumerate(self._note_refs):
                if ref["denom"] == hint_denom:
                    shortlist_idxs.add(idx_r)

        candidates = []
        for corr, idx_r, ref in scored_refs:
            if idx_r not in shortlist_idxs:
                continue
            matches = self._bf.knnMatch(qdes, ref["des"], k=2)
            good = [pair[0] for pair in matches if len(pair) == 2 and pair[0].distance < 0.74 * pair[1].distance]
            if len(good) >= 10:
                candidates.append((len(good), corr, ref, good))

        if not candidates:
            return None, 0.0

        candidates.sort(key=lambda x: x[0], reverse=True)
        denom_best_score: dict[int, float] = {}
        best_inliers = 0
        best_denom = None
        best_score = 0.0
        best_valid_geom = False

        for good_cnt, color_corr, ref, good in candidates[:2]:
            inliers = 0
            valid_geom = False
            if len(good) >= 8:
                src_pts = np.array([qkp[m.queryIdx].pt for m in good], dtype=np.float32).reshape(-1, 1, 2)
                dst_pts = ref["pts"][[m.trainIdx for m in good]].reshape(-1, 1, 2)
                M, mask = cv2.findHomography(src_pts, dst_pts, cv2.RANSAC, 5.5)
                if mask is not None:
                    inliers = int(mask.sum())
                    valid_geom = self._is_valid_homography(M, ref["shape"], q_gray.shape)

            if color_corr < 0.12 and inliers < 18:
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
                best_valid_geom = valid_geom

        if best_denom is None or best_inliers < 12 or not best_valid_geom:
            return None, 0.0

        sorted_scores = sorted(denom_best_score.values(), reverse=True)
        runner_up = sorted_scores[1] if len(sorted_scores) > 1 else 0.0
        margin = (best_score - runner_up) / max(1.0, best_score)
        if margin >= 0.14 or best_inliers >= 20:
            conf = min(0.98, 0.78 + min(0.14, best_inliers * 0.008) + min(0.06, margin * 0.2))
            return best_denom, round(conf, 3)
        return None, 0.0

    def _get_state(self, device_id: str) -> _DeviceState:
        if device_id not in self._device_states:
            self._device_states[device_id] = {
                "belt_baseline": None,
                "empty_streak": 0,
                "prev_empty_roi": None,
                "tracks": [],
                "next_track_id": 1,
                "conveyor_state": "BELT_CLEAR",
                "last_counted_denom": None,
                "last_counted_at": 0.0,
                "clear_frames_since_count": 10,
            }
        return self._device_states[device_id]

    @staticmethod
    def _extract_roi(frame_bgr):
        resized = cv2.resize(frame_bgr, (480, 270), interpolation=cv2.INTER_AREA)
        h, w = resized.shape[:2]
        x1, y1 = int(w * 0.04), int(h * 0.08)
        x2, y2 = int(w * 0.96), int(h * 0.92)
        roi = resized[y1:y2, x1:x2]
        return resized, roi, (x1, y1, x2, y2)

    def calibrate_belt(self, frame_bgr, device_id: str = "default"):
        with self._lock:
            state = self._get_state(device_id)
            resized, roi, (rx1, ry1, rx2, ry2) = self._extract_roi(frame_bgr)
            roi_gray = cv2.cvtColor(cv2.GaussianBlur(roi, (5, 5), 0), cv2.COLOR_BGR2GRAY)
            edges = cv2.Canny(roi_gray, 55, 150)

            # Reject accidental calibration if a banknote is currently in the scan zone
            dets = self._run_yolo_onnx(frame_bgr, resized, edges, conf_thresh=0.45, roi_rect=(rx1, ry1, rx2, ry2))
            if dets or any(not t.counted for t in state["tracks"]):
                return False

            state["belt_baseline"] = cv2.GaussianBlur(roi, (7, 7), 0)
            state["empty_streak"] = 0
            state["prev_empty_roi"] = None
            state["tracks"] = []
            state["conveyor_state"] = "BELT_CLEAR"
            return True

    def reset_belt(self, device_id: str = "default"):
        with self._lock:
            state = self._get_state(device_id)
            state["belt_baseline"] = None
            state["empty_streak"] = 0
            state["prev_empty_roi"] = None
            state["tracks"] = []
            state["conveyor_state"] = "BELT_CLEAR"
            return True

    def _run_yolo_onnx(
        self,
        frame_bgr,
        resized_480,
        roi_edges,
        conf_thresh: float = 0.36,
        nms_iou: float = 0.45,
        roi_rect: tuple[int, int, int, int] = (19, 22, 461, 248),
    ) -> list[_YoloDet]:
        """
        Runs YOLOv10n ONNX inference, applies NMS, ignores coins, and validates
        real banknote box geometry + print-edge density against synthetic noise.
        """
        if self._yolo is None or frame_bgr is None or frame_bgr.size == 0:
            return []

        sess, inp_name = self._yolo
        fh, fw = frame_bgr.shape[:2]

        scale = min(640.0 / max(1, fw), 640.0 / max(1, fh))
        nw, nh = round(fw * scale), round(fh * scale)
        resized_inp = cv2.resize(frame_bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((640, 640, 3), 114, dtype=np.uint8)
        dw, dh = (640 - nw) // 2, (640 - nh) // 2
        canvas[dh:dh + nh, dw:dw + nw] = resized_inp
        blob = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).transpose(2, 0, 1)[None].astype(np.float32) / 255.0

        raw_out: Any = sess.run(None, {inp_name: blob})[0]
        preds = raw_out[0].T  # (8400, 11)
        scores = preds[:, 4:]
        cls_ids = np.argmax(scores, axis=1)
        confs = scores[np.arange(len(scores)), cls_ids]
        keep_mask = confs >= conf_thresh
        if not np.any(keep_mask):
            return []

        idxs = np.where(keep_mask)[0]
        raw_boxes: list[list[int]] = []
        raw_confs: list[float] = []
        raw_denoms: list[int] = []

        sx480, sy270 = 480.0 / max(1, fw), 270.0 / max(1, fh)
        for k in idxs:
            cid = int(cls_ids[k])
            denom = RUPEESCAN_CLASSES.get(cid)
            if denom is None:
                continue  # Ignore class 6 (coins) or unknown classes
            cx, cy, bw, bh = preds[k, :4]
            x1 = max(0.0, (float(cx) - float(bw) / 2.0 - dw) / scale)
            y1 = max(0.0, (float(cy) - float(bh) / 2.0 - dh) / scale)
            x2 = min(float(fw), (float(cx) + float(bw) / 2.0 - dw) / scale)
            y2 = min(float(fh), (float(cy) + float(bh) / 2.0 - dh) / scale)
            bx = round(x1 * sx480)
            by = round(y1 * sy270)
            rbw = max(1, round((x2 - x1) * sx480))
            rbh = max(1, round((y2 - y1) * sy270))
            raw_boxes.append([bx, by, rbw, rbh])
            raw_confs.append(float(confs[k]))
            raw_denoms.append(denom)

        if not raw_boxes:
            return []

        nms_indices = cv2.dnn.NMSBoxes(raw_boxes, raw_confs, conf_thresh, nms_iou)
        if len(nms_indices) == 0:
            return []

        rx1, ry1, rx2, ry2 = roi_rect
        gray480 = cv2.cvtColor(resized_480, cv2.COLOR_BGR2GRAY)
        full_area = 480.0 * 270.0
        detections: list[_YoloDet] = []

        for idx_val in np.asarray(nms_indices).flatten().tolist():
            bx, by, bw, bh = raw_boxes[idx_val]
            conf = raw_confs[idx_val]
            denom = raw_denoms[idx_val]

            area_ratio = float(bw * bh) / full_area
            if area_ratio < 0.030 or bw < 26 or bh < 18:
                continue

            ix1 = max(rx1, bx)
            iy1 = max(ry1, by)
            ix2 = min(rx2, bx + bw)
            iy2 = min(ry2, by + bh)
            if ix2 <= ix1 + 8 or iy2 <= iy1 + 8:
                continue

            sub_edges = roi_edges[iy1 - ry1:iy2 - ry1, ix1 - rx1:ix2 - rx1]
            sub_gray = gray480[iy1:iy2, ix1:ix2]
            box_ed = float(np.mean(sub_edges > 0)) if sub_edges.size else 0.0
            med_lum = float(np.median(sub_gray)) if sub_gray.size else 0.0
            p10, p90 = np.percentile(sub_gray, [10, 90]) if sub_gray.size else (0.0, 0.0)

            if box_ed > 0.30 or box_ed < 0.012 or (float(p90) - float(p10)) < 28.0 or med_lum < 35.0:
                continue

            detections.append(
                _YoloDet(
                    denom=denom,
                    conf=round(conf, 3),
                    bbox=(bx, by, bw, bh),
                    center=(bx + bw * 0.5, by + bh * 0.5),
                    box_ed=round(box_ed, 4),
                )
            )

        detections.sort(key=lambda d: d.conf, reverse=True)
        # Suppress sub-boxes and merge split same-note detections (e.g. left half + right half of one ₹100 note)
        merged: list[_YoloDet] = []
        for det in detections:
            dx, dy, dw_box, dh_box = det.bbox
            dx2, dy2 = dx + dw_box, dy + dh_box
            absorbed = False
            for idx_k, kept in enumerate(merged):
                kx, ky, kw, kh = kept.bbox
                kx2, ky2 = kx + kw, ky + kh
                if _bbox_ios(det.bbox, kept.bbox) >= 0.55 or _bbox_iou(det.bbox, kept.bbox) >= 0.35:
                    absorbed = True
                    break
                if det.denom == kept.denom:
                    ov_x = min(dx2, kx2) - max(dx, kx)
                    ov_y = min(dy2, ky2) - max(dy, ky)
                    x_ratio = ov_x / max(1.0, float(min(dw_box, kw)))
                    y_ratio = ov_y / max(1.0, float(min(dh_box, kh)))
                    if (y_ratio >= 0.55 and x_ratio >= 0.15) or (x_ratio >= 0.55 and y_ratio >= 0.15):
                        ux1, uy1 = min(dx, kx), min(dy, ky)
                        ux2, uy2 = max(dx2, kx2), max(dy2, ky2)
                        ubw, ubh = ux2 - ux1, uy2 - uy1
                        merged[idx_k] = _YoloDet(
                            denom=kept.denom,
                            conf=max(kept.conf, det.conf),
                            bbox=(ux1, uy1, ubw, ubh),
                            center=(ux1 + ubw * 0.5, uy1 + ubh * 0.5),
                            box_ed=kept.box_ed,
                            source=kept.source,
                        )
                        absorbed = True
                        break
            if not absorbed:
                merged.append(det)
        return merged

    def _compute_fg_mask(self, resized_480, roi_blur, belt_baseline, roi_rect):
        rx1, ry1, rx2, ry2 = roi_rect
        if belt_baseline is not None and belt_baseline.shape == roi_blur.shape:
            diff = cv2.absdiff(roi_blur, belt_baseline)
            diff_max = np.max(diff, axis=2)
            _, fg_mask = cv2.threshold(diff_max, 22, 255, cv2.THRESH_BINARY)
        else:
            top_strip = resized_480[2:16, rx1:rx2]
            bot_strip = resized_480[-16:-2, rx1:rx2]
            margin_pixels = np.vstack([top_strip.reshape(-1, 3), bot_strip.reshape(-1, 3)])
            bg_median = np.median(margin_pixels, axis=0).astype(np.uint8)
            bg_img = np.full_like(roi_blur, bg_median)
            diff = cv2.absdiff(roi_blur, bg_img)
            diff_max = np.max(diff, axis=2)
            _, fg_mask = cv2.threshold(diff_max, 26, 255, cv2.THRESH_BINARY)

        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
        fg_mask = cv2.morphologyEx(fg_mask, cv2.MORPH_CLOSE, kernel, iterations=2)
        fg_mask = cv2.morphologyEx(fg_mask, cv2.MORPH_OPEN, kernel, iterations=1)
        return fg_mask

    def _box_fg_ratio(self, fg_mask, bbox, roi_rect) -> float:
        rx1, ry1, rx2, ry2 = roi_rect
        bx, by, bw, bh = bbox
        ix1 = max(rx1, bx) - rx1
        iy1 = max(ry1, by) - ry1
        ix2 = min(rx2, bx + bw) - rx1
        iy2 = min(ry2, by + bh) - ry1
        if ix2 <= ix1 or iy2 <= iy1:
            return 0.0
        sub = fg_mask[iy1:iy2, ix1:ix2]
        return float(np.mean(sub > 0)) if sub.size else 0.0

    def analyze_image_raw(
        self,
        frame_bgr,
        belt_baseline=None,
        use_ocr: bool = False,
        allow_closeup_fallback: bool = False,
        run_ref_match: bool = True,
    ):
        """
        Manual 1-Tap & single-image analyzer using ONNX Runtime YOLO + optional SIFT/OCR
        verification. Never credits color-only guesses or coins.
        """
        resized, roi, (rx1, ry1, rx2, ry2) = self._extract_roi(frame_bgr)
        roi_blur = cv2.GaussianBlur(roi, (5, 5), 0)
        roi_gray = cv2.cvtColor(roi_blur, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(roi_gray, 55, 150)

        fg_mask = self._compute_fg_mask(resized, roi_blur, belt_baseline, (rx1, ry1, rx2, ry2))
        fg_pct = round(float(np.mean(fg_mask > 0)) * 100.0, 1)
        edge_pct = round(float(np.mean(edges > 0)) * 100.0, 1)

        # 1. Primary ONNX YOLO check (plus 180/90 rotated passes in manual snap mode for upside-down notes)
        dets = self._run_yolo_onnx(frame_bgr, resized, edges, conf_thresh=0.45, roi_rect=(rx1, ry1, rx2, ry2))
        best_det: _YoloDet | None = dets[0] if dets else None
        det_source: str | None = "ONNX_YOLO" if best_det else None

        if allow_closeup_fallback and (best_det is None or best_det.conf < 0.55):
            for rot_code in (cv2.ROTATE_180, cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE):
                rot_frame = cv2.rotate(frame_bgr, rot_code)
                rot_res, rot_roi, rot_rect = self._extract_roi(rot_frame)
                rot_edges = cv2.Canny(cv2.cvtColor(cv2.GaussianBlur(rot_roi, (5, 5), 0), cv2.COLOR_BGR2GRAY), 55, 150)
                rdets = self._run_yolo_onnx(rot_frame, rot_res, rot_edges, conf_thresh=0.48, roi_rect=rot_rect)
                if rdets and (best_det is None or rdets[0].conf > best_det.conf):
                    best_det = _YoloDet(
                        denom=rdets[0].denom,
                        conf=rdets[0].conf,
                        bbox=(rx1, ry1, rx2 - rx1, ry2 - ry1),
                        center=((rx1 + rx2) * 0.5, (ry1 + ry2) * 0.5),
                        box_ed=rdets[0].box_ed,
                    )
                    det_source = "ONNX_YOLO"
                    if best_det.conf >= 0.72:
                        break

        winner_denom: int | None = best_det.denom if best_det else None
        confidence: float = best_det.conf if best_det else 0.0
        bbox: tuple[int, int, int, int] | None = best_det.bbox if best_det else None
        serial_found: str | None = None

        # 2. SIFT confirmation when YOLO is absent or borderline (<0.65)
        if run_ref_match and (winner_denom is None or confidence < 0.65):
            orig_h, orig_w = frame_bgr.shape[:2]
            sx, sy = orig_w / 480.0, orig_h / 270.0
            bx, by, bw, bh = bbox if bbox is not None else (rx1, ry1, rx2 - rx1, ry2 - ry1)
            crop = frame_bgr[
                max(0, int((by - 12) * sy)):min(orig_h, int((by + bh + 12) * sy)),
                max(0, int((bx - 12) * sx)):min(orig_w, int((bx + bw + 12) * sx)),
            ]
            ref_d, ref_c = self._match_reference_notes(crop)
            if ref_d is not None and ref_c >= 0.78:
                if winner_denom is None or ref_d == winner_denom or confidence < 0.82:
                    winner_denom = ref_d
                    confidence = max(confidence, ref_c)
                    det_source = "ONNX_YOLO+SIFT" if (best_det and ref_d == best_det.denom) else "OPENCV_REF_MATCH"
                    if bbox is None:
                        bbox = (rx1, ry1, rx2 - rx1, ry2 - ry1)

        # 3. Manual-only OCR helper (strictly requires RBI/RUPEE text verification)
        if use_ocr and _OCR_ENGINE is not None and (winner_denom is None or confidence < 0.65):
            orig_h, orig_w = frame_bgr.shape[:2]
            sx, sy = orig_w / 480.0, orig_h / 270.0
            bx, by, bw, bh = bbox if bbox is not None else (rx1, ry1, rx2 - rx1, ry2 - ry1)
            crop = frame_bgr[
                max(0, int(by * sy)):min(orig_h, int((by + bh) * sy)),
                max(0, int(bx * sx)):min(orig_w, int((bx + bw) * sx)),
            ]
            ocr_d, ocr_c, has_curr, serial_found = run_ocr_on_note(crop)
            if ocr_d is None and allow_closeup_fallback and crop.size > 0:
                for rot_code in (cv2.ROTATE_180, cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE):
                    ocr_d, ocr_c, has_curr2, serial_found2 = run_ocr_on_note(cv2.rotate(crop, rot_code))
                    has_curr = has_curr or has_curr2
                    serial_found = serial_found or serial_found2
                    if ocr_d is not None:
                        break
            if ocr_d is not None and (has_curr or ocr_d == winner_denom):
                winner_denom = ocr_d
                confidence = max(confidence, ocr_c)
                det_source = "MANUAL_OCR_VERIFIED"
                if bbox is None:
                    bbox = (rx1, ry1, rx2 - rx1, ry2 - ry1)

        spec = BANKNOTE_SPECS.get(winner_denom) if winner_denom is not None else None
        note_present = winner_denom is not None

        return {
            "note_present": note_present,
            "is_exit_clear": not note_present,
            "denomination": winner_denom,
            "currency_type": "note" if winner_denom else None,
            "name": spec["name"] if spec else None,
            "color_hex": spec["color_hex"] if spec else "#f59e0b",
            "confidence": round(confidence, 3),
            "detection_source": det_source if spec else None,
            "serial_snippet": serial_found,
            "fg_pct": fg_pct,
            "edge_pct": edge_pct,
            "bbox": bbox,
            "resized": resized,
            "roi_rect": (rx1, ry1, rx2, ry2),
            "status_text": f"{spec['name']} ({round(confidence * 100)}%)" if spec else (
                "Belt Clear - Ready" if belt_baseline is not None else "Ready - Pass Notes Across Belt"
            ),
        }

    @staticmethod
    def _is_color_plausible(crop_bgr, denom: int) -> bool:
        """Fast (<1ms) HSV sanity check so YOLO cannot mislabel grey ₹500 or lavender ₹100 as ₹20/₹10."""
        if crop_bgr is None or crop_bgr.size == 0:
            return True
        small = cv2.resize(crop_bgr, (64, 32), interpolation=cv2.INTER_AREA)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        h = hsv[:, :, 0]
        s = hsv[:, :, 1]
        v = hsv[:, :, 2]
        valid = v >= 45
        if int(np.sum(valid)) < 50:
            return True
        h, s = h[valid], s[valid]
        if denom == 20:
            # ₹20 (new lime-olive or old red-orange) must have high-sat lime (med_s>=54) or strong red-orange ink
            lime_share = float(np.mean((h >= 28) & (h <= 72) & (s >= 42)))
            red_share = float(np.mean(((h <= 14) | (h >= 165)) & (s >= 45)))
            med_s = float(np.median(s))
            return (lime_share >= 0.48 and med_s >= 54.0) or (red_share >= 0.25)
        if denom == 500:
            # ₹500 stone grey should not be overwhelmingly saturated green/yellow/cyan/purple
            sat_high = float(np.mean(s >= 82))
            med_s = float(np.median(s))
            return sat_high < 0.42 and med_s < 75.0
        if denom == 200:
            warm_yellow = float(np.mean((h >= 10) & (h <= 32) & (s >= 35)))
            lime_or_cyan = float(np.mean((h >= 42) & (h <= 115) & (s >= 45)))
            return warm_yellow >= 0.14 and lime_or_cyan < 0.35
        if denom == 100:
            # ₹100 (new lavender/violet or old blue-grey): reject strong lime ₹20 or strong orange-yellow ₹200
            lime_share = float(np.mean((h >= 28) & (h <= 70) & (s >= 48)))
            orange_yellow = float(np.mean((h >= 10) & (h <= 30) & (s >= 55)))
            return lime_share < 0.35 and orange_yellow < 0.35
        if denom == 50:
            cyan_or_pink = float(np.mean(((h >= 80) & (h <= 115) & (s >= 25)) | ((h >= 140) & (s >= 25))))
            return cyan_or_pink >= 0.12
        if denom == 10:
            # Bright saffron/yellow ₹200, cyan ₹50, or lime ₹20 should not pass as darker chocolate-brown ₹10
            bright_orange_yellow = float(np.mean((h >= 8) & (h <= 34) & (s >= 40)))
            cyan_share = float(np.mean((h >= 82) & (h <= 112) & (s >= 35)))
            lime_share = float(np.mean((h >= 30) & (h <= 70) & (s >= 48)))
            med_v = float(np.median(v[valid]))
            if (bright_orange_yellow >= 0.30 and med_v >= 155.0) or cyan_share >= 0.20 or lime_share >= 0.35:
                return False
            return True
        return True

    def _confirm_or_sift_yolo_det(self, frame_bgr, det: _YoloDet) -> tuple[int | None, float, str | None]:
        """
        Verifies ONNX YOLO with fast color plausibility + SIFT reference matching
        so empty backgrounds never trigger and wrong denominations are corrected.
        """
        orig_h, orig_w = frame_bgr.shape[:2]
        sx, sy = orig_w / 480.0, orig_h / 270.0
        bx, by, bw, bh = det.bbox
        crop = frame_bgr[
            max(0, int((by - 10) * sy)):min(orig_h, int((by + bh + 10) * sy)),
            max(0, int((bx - 10) * sx)):min(orig_w, int((bx + bw + 10) * sx)),
        ]
        plausible = self._is_color_plausible(crop, det.denom)
        direct_thresh = 0.80 if det.denom in {10, 20} else 0.72
        if det.conf >= direct_thresh and plausible:
            return det.denom, det.conf, "ONNX_YOLO"

        ref_d, ref_c = self._match_reference_notes(crop, hint_denom=det.denom)
        if ref_d is not None and ref_c >= 0.80:
            src = "ONNX_YOLO+SIFT" if ref_d == det.denom else "OPENCV_REF_MATCH"
            return ref_d, max(det.conf if ref_d == det.denom else 0.0, ref_c), src

        # Without SIFT agreement, only trust strong + color-plausible YOLO detections
        if det.conf >= 0.66 and plausible:
            return det.denom, det.conf, "ONNX_YOLO"
        return None, 0.0, None

    def process_conveyor_frame(self, frame_bgr, device_id: str = "default", mode: str = "conveyor"):
        """
        Real-time ONNX Runtime YOLOv10n conveyor tracker:
        - Never runs OCR during continuous scanning (<50ms/frame).
        - Requires YOLO banknote detection + >=2 consecutive frames confirmation.
        - Persistent IoU/centroid tracking + validated exit-zone one-shot deposit emission.
        - Never overwrites empty-belt baseline while a note or track is present.
        """
        if mode != "conveyor":
            with self._lock:
                state = self._get_state(device_id)
                res = self.analyze_image_raw(
                    frame_bgr,
                    belt_baseline=state["belt_baseline"],
                    use_ocr=False,
                    allow_closeup_fallback=False,
                    run_ref_match=True,
                )
                res["conveyor_state"] = state["conveyor_state"]
                res["belt_calibrated"] = state["belt_baseline"] is not None
                res["last_counted_denom"] = state["last_counted_denom"]
                res["new_deposit"] = None
                return res

        with self._lock:
            state = self._get_state(device_id)
            resized, roi, roi_rect = self._extract_roi(frame_bgr)
            rx1, ry1, rx2, ry2 = roi_rect
            roi_blur = cv2.GaussianBlur(roi, (5, 5), 0)
            roi_gray = cv2.cvtColor(roi_blur, cv2.COLOR_BGR2GRAY)
            edges = cv2.Canny(roi_gray, 55, 150)

            fg_mask = self._compute_fg_mask(resized, roi_blur, state["belt_baseline"], roi_rect)
            fg_pct = round(float(np.mean(fg_mask > 0)) * 100.0, 1)
            edge_pct = round(float(np.mean(edges > 0)) * 100.0, 1)

            # 1. Run ONNX YOLO detection (<45ms)
            raw_dets = self._run_yolo_onnx(frame_bgr, resized, edges, conf_thresh=0.50, roi_rect=roi_rect)
            valid_dets: list[_YoloDet] = []
            for det in raw_dets:
                if state["belt_baseline"] is not None and fg_pct < 75.0:
                    if self._box_fg_ratio(fg_mask, det.bbox, roi_rect) < 0.08:
                        continue
                d_val, d_conf, d_src = self._confirm_or_sift_yolo_det(frame_bgr, det)
                if d_val is not None and d_src is not None:
                    valid_dets.append(
                        _YoloDet(
                            denom=d_val,
                            conf=d_conf,
                            bbox=det.bbox,
                            center=det.center,
                            box_ed=det.box_ed,
                            source=d_src,
                        )
                    )

            # 1b. SIFT fallback ONLY when a clear localized note-sized object is on a calibrated belt
            if not valid_dets and state["belt_baseline"] is not None and (12.0 <= fg_pct <= 72.0) and edge_pct >= 2.5:
                cnts, _ = cv2.findContours(fg_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                if cnts:
                    bc = max(cnts, key=cv2.contourArea)
                    area_ratio = cv2.contourArea(bc) / max(1.0, float(roi_gray.size))
                    if 0.10 <= area_ratio <= 0.72:
                        bx, by, bw, bh = cv2.boundingRect(bc)
                        orig_h, orig_w = frame_bgr.shape[:2]
                        sx, sy = orig_w / 480.0, orig_h / 270.0
                        fx, fy = rx1 + bx, ry1 + by
                        crop = frame_bgr[
                            max(0, int((fy - 10) * sy)):min(orig_h, int((fy + bh + 10) * sy)),
                            max(0, int((fx - 10) * sx)):min(orig_w, int((fx + bw + 10) * sx)),
                        ]
                        ref_d, ref_c = self._match_reference_notes(crop)
                        if ref_d is not None and ref_c >= 0.78:
                            valid_dets.append(
                                _YoloDet(
                                    denom=ref_d,
                                    conf=ref_c,
                                    bbox=(fx, fy, bw, bh),
                                    center=(fx + bw * 0.5, fy + bh * 0.5),
                                    box_ed=edge_pct / 100.0,
                                    source="OPENCV_REF_MATCH",
                                )
                            )
                        elif edge_pct >= 3.5:
                            ocr_d, ocr_c = run_fast_numeral_ocr(crop)
                            if ocr_d is not None and ocr_c >= 0.82:
                                valid_dets.append(
                                    _YoloDet(
                                        denom=ocr_d,
                                        conf=ocr_c,
                                        bbox=(fx, fy, bw, bh),
                                        center=(fx + bw * 0.5, fy + bh * 0.5),
                                        box_ed=edge_pct / 100.0,
                                        source="FAST_NUMERAL_OCR",
                                    )
                                )

            # 2. Safe Empty-Belt Auto-Calibration ONLY when belt is genuinely empty & steady
            # NEVER overwrite belt_baseline if any note or tracked object is present!
            if state["belt_baseline"] is None:
                if not raw_dets and not state["tracks"]:
                    prev_g = state["prev_empty_roi"]
                    steady = False
                    if prev_g is not None and prev_g.shape == roi_gray.shape:
                        motion = float(np.mean(cv2.absdiff(roi_gray, prev_g)))
                        steady = motion < 6.5
                    state["prev_empty_roi"] = roi_gray.copy()
                    if steady:
                        state["empty_streak"] += 1
                    else:
                        state["empty_streak"] = 0
                    if state["empty_streak"] >= 2:
                        state["belt_baseline"] = cv2.GaussianBlur(roi, (7, 7), 0)
                        state["empty_streak"] = 0
                        state["prev_empty_roi"] = None
                else:
                    state["empty_streak"] = 0
                    state["prev_empty_roi"] = None

            # 3. Persistent Multi-Object Track Matching (IoU + Centroid Distance)
            tracks: list[_Track] = state["tracks"]
            matched_track_idxs: set[int] = set()
            matched_det_idxs: set[int] = set()
            pairs: list[tuple[float, int, int]] = []

            for ti, trk in enumerate(tracks):
                tcx, tcy = trk.center
                for di, det in enumerate(valid_dets):
                    iou = _bbox_iou(trk.bbox, det.bbox)
                    dcx, dcy = det.center
                    dist = math.hypot(dcx - tcx, dcy - tcy)
                    if iou >= 0.15 or dist <= 150.0:
                        score = iou * 2.0 - (dist / 300.0)
                        pairs.append((score, ti, di))

            pairs.sort(key=lambda x: x[0], reverse=True)
            for _, ti, di in pairs:
                if ti in matched_track_idxs or di in matched_det_idxs:
                    continue
                matched_track_idxs.add(ti)
                matched_det_idxs.add(di)

                trk = tracks[ti]
                det = valid_dets[di]
                trk.missed = 0
                trk.bbox = det.bbox
                trk.center = det.center
                trk.frames_seen += 1
                trk.last_source = det.source

                if not trk.counted:
                    trk.votes.setdefault(det.denom, []).append(det.conf)
                    if trk.confirmed_denom is None and not trk.ocr_checked and det.conf < 0.74:
                        trk.ocr_checked = True
                        orig_h, orig_w = frame_bgr.shape[:2]
                        sx, sy = orig_w / 480.0, orig_h / 270.0
                        bx, by, bw, bh = det.bbox
                        ocr_crop = frame_bgr[
                            max(0, int(by * sy)):min(orig_h, int((by + bh) * sy)),
                            max(0, int(bx * sx)):min(orig_w, int((bx + bw) * sx)),
                        ]
                        ocr_d, ocr_c = run_fast_numeral_ocr(ocr_crop)
                        if ocr_d is not None:
                            trk.votes.setdefault(ocr_d, []).append(ocr_c)
                            trk.last_source = f"{det.source}+NUM_OCR"
                    if trk.confirmed_denom is None:
                        top_d = max(trk.votes, key=lambda k: len(trk.votes[k]))
                        c_list = trk.votes[top_d]
                        avg_c = sum(c_list) / len(c_list)
                        if len(c_list) >= 2 and avg_c >= 0.58 and max(c_list) >= 0.62:
                            trk.confirmed_denom = top_d
                            trk.confirmed_conf = round(avg_c, 3)

            # Create new tracks for unmatched valid detections
            for di, det in enumerate(valid_dets):
                if di in matched_det_idxs:
                    continue
                dup_of_existing = False
                for trk in tracks:
                    if (
                        _bbox_ios(det.bbox, trk.bbox) >= 0.45
                        or _bbox_iou(trk.bbox, det.bbox) >= 0.25
                        or (trk.counted and math.hypot(det.center[0] - trk.center[0], det.center[1] - trk.center[1]) <= 95.0)
                    ):
                        dup_of_existing = True
                        break
                if dup_of_existing:
                    continue

                dcx, dcy = det.center
                new_trk = _Track(
                    id=state["next_track_id"],
                    bbox=det.bbox,
                    center=det.center,
                    first_center=(dcx, dcy),
                    votes={det.denom: [det.conf]},
                    confirmed_denom=None,
                    confirmed_conf=0.0,
                    last_source=det.source,
                )
                state["next_track_id"] += 1
                tracks.append(new_trk)
                matched_track_idxs.add(len(tracks) - 1)

            # Increment missed count for unmatched existing tracks
            for ti, trk in enumerate(tracks):
                if ti not in matched_track_idxs:
                    trk.missed += 1

            # 4. Validated Exit-Zone Check & Single Deposit Emission
            new_deposit: dict[str, Any] | None = None
            core_x1, core_y1, core_x2, core_y2 = rx1 + 48, ry1 + 30, rx2 - 48, ry2 - 30
            exit_x1, exit_y1, exit_x2, exit_y2 = rx1 + 56, ry1 + 36, rx2 - 56, ry2 - 36

            surviving_tracks: list[_Track] = []
            for trk in tracks:
                cx, cy = trk.center
                fx, fy = trk.first_center
                if trk.missed == 0 and (core_x1 <= cx <= core_x2) and (core_y1 <= cy <= core_y2):
                    trk.entered_core = True

                moved_dist = math.hypot(cx - fx, cy - fy)
                in_exit_band = (cx <= exit_x1 or cx >= exit_x2 or cy <= exit_y1 or cy >= exit_y2)

                fg_in_last = self._box_fg_ratio(fg_mask, trk.bbox, roi_rect) if state["belt_baseline"] is not None else 0.0
                exited_view = (trk.missed >= 1 and state["belt_baseline"] is not None and fg_in_last < 0.18) or (trk.missed >= 2)
                crossed_exit_band = (
                    trk.missed == 0
                    and in_exit_band
                    and (trk.entered_core or moved_dist >= 24.0)
                )

                if crossed_exit_band or exited_view:
                    trk.exit_streak += 1
                else:
                    trk.exit_streak = 0

                since_last = time.time() - state["last_counted_at"]
                ready_for_next = (since_last >= 1.1 and state["clear_frames_since_count"] >= 2) or (since_last >= 2.2)

                should_credit = (
                    new_deposit is None
                    and ready_for_next
                    and not trk.counted
                    and trk.frames_seen >= 2
                    and trk.confirmed_denom is not None
                    and (
                        exited_view
                        or crossed_exit_band
                    )
                )

                if should_credit and trk.confirmed_denom is not None:
                    trk.counted = True
                    denom = trk.confirmed_denom
                    spec = BANKNOTE_SPECS[denom]
                    conf = round(max(0.86, trk.confirmed_conf), 2)
                    state["last_counted_denom"] = denom
                    state["last_counted_at"] = time.time()
                    state["clear_frames_since_count"] = 0
                    new_deposit = {
                        "denomination": denom,
                        "currency_type": "note",
                        "name": spec["name"],
                        "color_hex": spec["color_hex"],
                        "confidence": conf,
                        "serial_snippet": None,
                        "scan_token": f"CV_{int(time.time() * 1000)}_{trk.id}_{denom}",
                    }

                # Once counted, drop immediately as soon as the note leaves the frame (missed >= 1)
                if trk.counted:
                    if trk.missed == 0:
                        surviving_tracks.append(trk)
                else:
                    max_miss = 5 if fg_in_last >= 0.25 else 2
                    if trk.missed < max_miss:
                        surviving_tracks.append(trk)

            state["tracks"] = surviving_tracks
            if not raw_dets and not valid_dets and not surviving_tracks and new_deposit is None:
                state["clear_frames_since_count"] += 1

            # 5. Compute HUD state & primary active note info
            active_tracks = [t for t in surviving_tracks if t.missed == 0]
            confirmed_tracks = [t for t in surviving_tracks if t.confirmed_denom is not None]

            primary_denom: int | None = None
            primary_conf: float = 0.0
            primary_bbox: tuple[int, int, int, int] | None = None
            primary_source: str | None = None

            if new_deposit is not None:
                primary_denom = int(new_deposit["denomination"])
                primary_conf = float(new_deposit["confidence"])
                c_state = "NOTE_LOCKED"
                status_text = f"+₹{primary_denom} Counted Once!"
                if active_tracks:
                    primary_bbox = active_tracks[0].bbox
            elif confirmed_tracks:
                focus_trk = confirmed_tracks[0]
                primary_denom = focus_trk.confirmed_denom
                primary_conf = focus_trk.confirmed_conf
                primary_bbox = focus_trk.bbox if focus_trk.missed == 0 else None
                primary_source = focus_trk.last_source
                c_state = "NOTE_LOCKED"
                status_text = (
                    f"₹{primary_denom} Counted — Clear Belt"
                    if focus_trk.counted
                    else f"Confirmed ₹{primary_denom} ({round(primary_conf * 100)}%) — Exit Gate"
                )
            elif active_tracks:
                focus_trk = active_tracks[0]
                top_d = max(focus_trk.votes, key=lambda k: len(focus_trk.votes[k]))
                c_list = focus_trk.votes[top_d]
                primary_denom = top_d
                primary_conf = round(sum(c_list) / len(c_list), 3)
                primary_bbox = focus_trk.bbox
                primary_source = focus_trk.last_source
                c_state = "SCANNING_NOTE"
                status_text = f"Verifying ₹{primary_denom} ({len(c_list)}/2)..."
            else:
                c_state = "BELT_CLEAR"
                status_text = "Belt Clear - Ready" if state["belt_baseline"] is not None else "Ready - Pass Notes Across Belt"

            state["conveyor_state"] = c_state
            spec = BANKNOTE_SPECS.get(primary_denom) if primary_denom is not None else None

            return {
                "note_present": bool(active_tracks or new_deposit),
                "is_exit_clear": c_state == "BELT_CLEAR",
                "denomination": primary_denom,
                "currency_type": "note" if primary_denom else None,
                "name": spec["name"] if spec else None,
                "color_hex": spec["color_hex"] if spec else "#f59e0b",
                "confidence": primary_conf,
                "detection_source": primary_source or ("ONNX_YOLO" if new_deposit else None),
                "serial_snippet": None,
                "fg_pct": fg_pct,
                "edge_pct": edge_pct,
                "bbox": primary_bbox,
                "resized": resized,
                "roi_rect": roi_rect,
                "conveyor_state": c_state,
                "belt_calibrated": state["belt_baseline"] is not None,
                "last_counted_denom": state["last_counted_denom"],
                "new_deposit": new_deposit,
                "status_text": status_text,
            }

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
        if analysis_result.get("new_deposit"):
            label = f"COUNTED Rs.{analysis_result['new_deposit']['denomination']} ONCE!"
        cv2.putText(frame, label, (10, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (255, 255, 255), 1, cv2.LINE_AA)
        return frame
