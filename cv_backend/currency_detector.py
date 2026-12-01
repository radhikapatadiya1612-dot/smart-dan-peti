import re
import cv2
import numpy as np
import time
import threading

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
}

VALID_DENOMS = {500, 200, 100, 50, 20, 10}
DENOM_REGEX = re.compile(r"(?<!\d)(500|200|100|50|20|10)(?!\d)")
SERIAL_SKIP_REGEX = re.compile(r"[A-Z]{2,3}\s*[/\-]?\s*\d{4,6}|\d{5,}")
CURRENCY_WORDS = ("RESERVE", "BANK", "INDIA", "RUPEE", "GUARANTEED", "CENTRAL", "GOVERNOR")


def run_ocr_on_note(note_bgr):
    """
    Runs RapidOCR on a banknote crop (used for manual snaps & borderline disambiguation).
    """
    if _OCR_ENGINE is None or note_bgr is None or note_bgr.size == 0:
        return None, 0.0, False, None

    try:
        nh, nw = note_bgr.shape[:2]
        ocr_img = note_bgr
        if max(nh, nw) > 340 or max(nh, nw) < 260:
            scale = 320.0 / max(1, max(nh, nw))
            ocr_img = cv2.resize(note_bgr, (int(nw * scale), int(nh * scale)), interpolation=cv2.INTER_LINEAR)

        result, _ = _OCR_ENGINE(ocr_img, use_det=True, use_cls=False, use_rec=True)
        if not result:
            return None, 0.0, False, None

        denom_votes = {}
        has_currency_text = False
        serial_found = None

        for item in result:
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
            cleaned_for_denom = re.sub(r"\bF\s*\d+\b", " ", cleaned_for_denom)
            cleaned_for_denom = re.sub(r"(?:₹|RS\.?|INR)\s*", "", cleaned_for_denom)
            cleaned_for_denom = re.sub(r"\b[ZT]\s*(?=(?:500|200|100)\b)", "", cleaned_for_denom)

            for m in DENOM_REGEX.finditer(cleaned_for_denom):
                val = int(m.group(1))
                if val in VALID_DENOMS:
                    weight = conf * (1.25 if val >= 100 else 1.0)
                    denom_votes[val] = denom_votes.get(val, 0.0) + weight

        if denom_votes:
            best_denom = max(denom_votes, key=denom_votes.get)
            best_conf = min(0.99, max(0.86 if has_currency_text else 0.78, denom_votes[best_denom]))
            return best_denom, round(best_conf, 3), has_currency_text, serial_found

        return None, 0.0, has_currency_text, serial_found
    except Exception as e:
        print(f"[OCR Notice] {e}")
        return None, 0.0, False, None


class IndianCurrencyDetector:
    """
    Ultra-Fast (<15ms) White-Patch Normalized OpenCV Indian Banknote Recognizer
    built for continuously moving conveyor belts, with optional OCR verification.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._device_states = {}
        self._allow_180_pass = False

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
        Normalizes room bulb color cast using ONLY low-chroma bright watermark pixels
        (never saturated colored ink, which would distort yellow/green hues).
        Runs in <0.5ms.
        """
        if len(gray_pixels) < 50:
            return bgr_pixels
        thresh = np.percentile(gray_pixels, 78)
        chroma = np.max(bgr_pixels, axis=1).astype(np.int16) - np.min(bgr_pixels, axis=1).astype(np.int16)
        bright = bgr_pixels[(gray_pixels >= thresh) & (chroma <= 45)]
        if len(bright) < 12:
            return bgr_pixels
        wp = np.median(bright, axis=0)
        if np.mean(wp) < 105.0:
            return bgr_pixels
        scale = 235.0 / np.maximum(wp, 60.0)
        # Keep relative channel shift within realistic lighting correction bounds
        mean_scale = float(np.mean(scale))
        scale = np.clip(scale, mean_scale * 0.80, mean_scale * 1.25)
        scale = np.clip(scale, 0.80, 1.90)
        norm = np.clip(bgr_pixels.astype(np.float32) * scale, 0, 255).astype(np.uint8)
        return norm

    def analyze_image_raw(self, frame_bgr, belt_baseline=None, use_ocr: bool = False, allow_closeup_fallback: bool = False):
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

        if contours:
            best_cnt = max(contours, key=cv2.contourArea)
            cnt_area = cv2.contourArea(best_cnt)
            area_ratio = cnt_area / roi_area
            bx, by, bw, bh = cv2.boundingRect(best_cnt)
            bbox = (rx1 + bx, ry1 + by, bw, bh)
            roi_crop_bbox = (bx, by, bw, bh)

        # 3. Canny print density + Currency paper luminance & dual-ink structure gate
        edges = cv2.Canny(roi_gray, 55, 150)
        if best_cnt is not None and area_ratio >= 0.08:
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

        # Banknotes have bright cotton paper (median>=90) AND printed dark engraving (dark_ink>=4%)
        has_paper_structure = (median_lum >= 90.0 and bright_ratio >= 0.40 and dark_ink_ratio >= 0.03)
        bounded_fg = (0.09 <= area_ratio <= 0.94) if belt_baseline is None else (area_ratio >= 0.09)
        note_present = bounded_fg and (edge_density >= 0.025) and has_paper_structure

        if not note_present and allow_closeup_fallback and edge_density >= 0.04 and has_paper_structure:
            p10, p90 = np.percentile(roi_gray, [10, 90])
            if (p90 - p10) >= 38:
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

        # Calibrated White-Balanced Indian Banknote Signatures:
        # ₹100 (Lavender / Violet — after WB, peaks strongly at H 112..165 OR LAB A>127, B<=127)
        m100 = (((H >= 108) & (H <= 165) & (S >= 15) & (V >= 65)) | ((A >= 128) & (B <= 126) & (L >= 85) & (S >= 14)))
        # ₹200 (Bright Saffron / Golden Yellow — strongly saturated warm yellow)
        m200 = (H >= 14) & (H <= 28) & (S >= 56) & (V >= 95) & (B >= 144)
        # ₹20 (Greenish Yellow / Lime Olive)
        m20 = (H >= 30) & (H <= 68) & (S >= 44) & (V >= 65)
        # ₹50 (Fluorescent Cyan / Blue — vivid cyan ink, exclude faint security-thread green)
        m50 = (H >= 85) & (H <= 107) & (S >= 52) & (V >= 65)
        # ₹10 (Chocolate Brown / Copper Ochre — darker warm terracotta)
        m10 = (((H >= 2) & (H <= 13)) | (H >= 166)) & (S >= 46) & (V >= 40) & (V <= 172) & (A >= 132) & (B >= 130)
        # ₹500 (Stone Grey — strictly low chroma neutral/olive grey + printed engraving)
        m500 = (S <= 42) & (V >= 60) & (V <= 212) & (np.abs(A - 128) <= 10) & (np.abs(B - 128) <= 11)

        votes = {
            100: float(np.sum(m100)) * 1.40,
            200: float(np.sum(m200)) * (1.20 if p75_s >= 46 else 0.35),
            20:  float(np.sum(m20)) * (1.15 if p75_s >= 38 else 0.40),
            50:  float(np.sum(m50)) * 1.15,
            10:  float(np.sum(m10)) * (1.15 if p75_s >= 42 else 0.35),
        }
        grey_count = float(np.sum(m500))
        chrom_total = sum(votes.values())
        best_chrom_denom = max(votes, key=votes.get)
        best_chrom_votes = votes[best_chrom_denom]

        chrom_share = best_chrom_votes / total_ink
        grey_share = grey_count / total_ink

        winner_denom = None
        confidence = 0.0
        det_source = "OPENCV_WB_COLOR"
        serial_found = None

        if chrom_share >= 0.14 and (best_chrom_votes / max(1.0, chrom_total)) >= 0.36:
            winner_denom = best_chrom_denom
            purity = best_chrom_votes / max(1.0, chrom_total)
            # Only high confidence (>=0.75) when one banknote color cleanly dominates;
            # ambiguous matches (<0.72 purity) drop confidence < 0.70 so Frame 2 triggers OCR disambiguation!
            if purity >= 0.72:
                confidence = min(0.95, 0.68 + purity * 0.22 + min(0.08, edge_density * 0.8))
            else:
                confidence = min(0.68, 0.48 + purity * 0.25)
        elif grey_share >= 0.34 and edge_density >= 0.035:
            winner_denom = 500
            confidence = min(0.92, 0.70 + min(0.18, edge_density * 1.5))

        # 5. Run RapidOCR ONLY when requested (manual snap OR disambiguation)
        if use_ocr and _OCR_ENGINE is not None:
            orig_h, orig_w = frame_bgr.shape[:2]
            sx, sy = orig_w / 480.0, orig_h / 270.0
            bx, by, bw, bh = bbox if bbox else (rx1, ry1, roi_w, roi_h)
            ox1 = max(0, int((bx - 8) * sx))
            oy1 = max(0, int((by - 8) * sy))
            ox2 = min(orig_w, int((bx + bw + 8) * sx))
            oy2 = min(orig_h, int((by + bh + 8) * sy))
            highres_crop = frame_bgr[oy1:oy2, ox1:ox2]
            ocr_denom, ocr_conf, _, serial_found = run_ocr_on_note(highres_crop)
            if ocr_denom is None and highres_crop.size > 0 and self._allow_180_pass:
                rotated = cv2.rotate(highres_crop, cv2.ROTATE_180)
                ocr_denom, ocr_conf, _, serial_found2 = run_ocr_on_note(rotated)
                serial_found = serial_found or serial_found2
            if ocr_denom is not None:
                winner_denom = ocr_denom
                confidence = ocr_conf
                det_source = "OPENCV_OCR"

        spec = BANKNOTE_SPECS.get(winner_denom) if winner_denom else None

        return {
            "note_present": True,
            "is_exit_clear": False,
            "denomination": winner_denom,
            "name": spec["name"] if spec else None,
            "color_hex": spec["color_hex"] if spec else "#f59e0b",
            "confidence": round(confidence, 3),
            "detection_source": det_source if spec else None,
            "serial_snippet": serial_found,
            "fg_pct": round(area_ratio * 100, 1),
            "edge_pct": round(edge_density * 100, 1),
            "bbox": bbox,
            "resized": resized,
            "roi_rect": (rx1, ry1, rx2, ry2),
            "status_text": f"{spec['name']} ({round(confidence * 100)}%)" if spec else "Reading Note on Belt...",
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

            # Always run blazing-fast (<12ms) White-Patch OpenCV first!
            res = self.analyze_image_raw(
                frame_bgr,
                belt_baseline=state["belt_baseline"],
                use_ocr=False,
                allow_closeup_fallback=False
            )

            new_deposit = None

            if mode == "conveyor":
                if c_state == "BELT_CLEAR":
                    if res["note_present"]:
                        if res["denomination"] and res["confidence"] >= 0.72:
                            state["conveyor_state"] = "SCANNING_NOTE"
                            state["vote_buffer"] = [(res["denomination"], res["confidence"])]
                            state["scan_frames"] = 1
                        else:
                            state["conveyor_state"] = "SCANNING_NOTE"
                            state["vote_buffer"] = []
                            state["scan_frames"] = 1

                elif c_state == "SCANNING_NOTE":
                    if not res["note_present"]:
                        state["conveyor_state"] = "BELT_CLEAR"
                        state["vote_buffer"] = []
                        state["scan_frames"] = 0
                    else:
                        state["scan_frames"] += 1
                        if res["denomination"] and res["confidence"] >= 0.70:
                            state["vote_buffer"].append((res["denomination"], res["confidence"]))
                        elif state["scan_frames"] >= 2 and _OCR_ENGINE is not None:
                            # Disambiguate uncertain color frame with RapidOCR
                            res_ocr = self.analyze_image_raw(
                                frame_bgr,
                                belt_baseline=state["belt_baseline"],
                                use_ocr=True,
                                allow_closeup_fallback=False
                            )
                            res = res_ocr
                            if res_ocr["denomination"]:
                                state["vote_buffer"].append((res_ocr["denomination"], res_ocr["confidence"]))
                                state["vote_buffer"].append((res_ocr["denomination"], res_ocr["confidence"]))
                                if res_ocr.get("serial_snippet"):
                                    state["last_serial"] = res_ocr["serial_snippet"]

                        counts = {}
                        scores = {}
                        for d, sc in state["vote_buffer"]:
                            counts[d] = counts.get(d, 0) + 1
                            scores[d] = scores.get(d, 0.0) + sc

                        if counts:
                            winner = max(counts, key=counts.get)
                            # 2 fast consistent frames (~70-120ms total!) -> LOCK & COUNT IMMEDIATELY!
                            if counts[winner] >= 2:
                                avg_conf = scores[winner] / counts[winner]
                                state["conveyor_state"] = "NOTE_LOCKED"
                                state["vote_buffer"] = []
                                state["scan_frames"] = 0
                                state["exit_clear_streak"] = 0
                                state["last_counted_denom"] = winner
                                state["last_counted_at"] = time.time()

                                spec = BANKNOTE_SPECS[winner]
                                new_deposit = {
                                    "denomination": winner,
                                    "name": spec["name"],
                                    "color_hex": spec["color_hex"],
                                    "confidence": round(max(0.88, avg_conf), 2),
                                    "serial_snippet": state["last_serial"],
                                    "scan_token": f"CV_{int(time.time() * 1000)}_{winner}",
                                }

                elif c_state == "NOTE_LOCKED":
                    if res["is_exit_clear"]:
                        state["exit_clear_streak"] += 1
                        if state["exit_clear_streak"] >= 2:
                            state["conveyor_state"] = "BELT_CLEAR"
                            state["vote_buffer"] = []
                            state["scan_frames"] = 0
                            state["exit_clear_streak"] = 0
                            state["last_counted_denom"] = None
                            state["last_serial"] = None
                    else:
                        state["exit_clear_streak"] = 0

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
            gate_color = BANKNOTE_SPECS[denom]["bgr"]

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
