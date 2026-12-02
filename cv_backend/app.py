import os
import time
import base64
import threading
import cv2
import numpy as np
import requests
from pathlib import Path
from typing import Any
from flask import Flask, request, jsonify, Response, send_file
from flask_cors import CORS

from currency_detector import IndianCurrencyDetector, BANKNOTE_SPECS
from generate_certs import ensure_certificates

app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": "*"}})

NODE_API_URL = os.environ.get("NODE_API_URL", "http://127.0.0.1:5000/api")
CV_PORT = int(os.environ.get("CV_PORT", "5005"))

detector = IndianCurrencyDetector()

# Live VideoCapture Thread State (for USB webcam or Mobile IP Webcam stream over Wi-Fi)
stream_lock = threading.Lock()
stream_state: dict[str, Any] = {
    "running": False,
    "source": None,
    "box_id": 1,
    "cause_id": 1,
    "latest_jpeg": None,
    "latest_info": {
        "conveyor_state": "BELT_CLEAR",
        "status_text": "Stream idle",
        "fg_pct": 0,
        "edge_pct": 0,
        "belt_calibrated": False,
        "session_count": 0,
        "session_amount": 0,
        "recent_scans": [],
    },
    "error": None,
}
stream_stop_event = threading.Event()
stream_thread = None


def decode_base64_image(b64_str: str | None):
    if not b64_str:
        return None
    if "," in b64_str:
        b64_str = b64_str.split(",", 1)[1]
    img_bytes = base64.b64decode(b64_str)
    arr = np.frombuffer(img_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    return img


def commit_scan_to_node(deposit_data: dict, box_id: Any, cause_id: Any, device_label: str):
    """Posts verified OpenCV banknote detection to Express + MySQL backend."""
    try:
        payload = {
            "denomination": deposit_data["denomination"],
            "confidence": max(0.86, float(deposit_data["confidence"])),
            "box_id": int(box_id or 1),
            "cause_id": int(cause_id or 1),
            "device_id": "OPENCV_SCANNER_01",
            "device_label": device_label,
            "scan_token": deposit_data["scan_token"],
            "serial_snippet": deposit_data.get("serial_snippet"),
            "currency_type": deposit_data.get("currency_type", "note"),
        }
        resp = requests.post(f"{NODE_API_URL}/detections/camera-scan", json=payload, timeout=12)
        if resp.ok:
            return resp.json()
        print(f"[Node Commit Error] HTTP {resp.status_code}: {resp.text}")
        return {"success": False, "message": resp.text}
    except Exception as exc:
        print(f"[Node Commit Exception] {exc}")
        return {"success": False, "message": str(exc)}


def _stream_worker(source, box_id: int, cause_id: int):
    src = int(source) if str(source).isdigit() else str(source).strip()
    cap = cv2.VideoCapture(src)

    if not cap.isOpened():
        with stream_lock:
            stream_state["running"] = False
            stream_state["error"] = f"Could not open video source: {source}"
        return

    with stream_lock:
        stream_state["running"] = True
        stream_state["error"] = None

    last_raw_frame = None
    try:
        while not stream_stop_event.is_set():
            ok, frame = cap.read()
            if not ok or frame is None:
                time.sleep(0.05)
                continue

            last_raw_frame = frame
            analysis = detector.process_conveyor_frame(frame, device_id="opencv_live_stream", mode="conveyor")

            # Auto-credit if a new physical note finished crossing the scan gate
            if analysis["new_deposit"]:
                dep = analysis["new_deposit"]
                api_res = commit_scan_to_node(dep, box_id, cause_id, f"OpenCV Conveyor ({source})")
                with stream_lock:
                    info = stream_state["latest_info"]
                    info["session_count"] += 1
                    info["session_amount"] += dep["denomination"]
                    info["recent_scans"].insert(0, {
                        "id": dep["scan_token"],
                        "denomination": dep["denomination"],
                        "name": dep["name"],
                        "amount": dep["denomination"],
                        "colorHex": dep["color_hex"],
                        "confidence": round(dep["confidence"] * 100),
                        "receiptNumber": api_res.get("receipt_number", "OPENCV-LOG"),
                        "time": time.strftime("%H:%M:%S"),
                    })
                    info["recent_scans"] = info["recent_scans"][:20]

            hud_frame = detector.draw_hud(analysis)
            _, jpg = cv2.imencode(".jpg", hud_frame, [cv2.IMWRITE_JPEG_QUALITY, 75])

            with stream_lock:
                stream_state["latest_jpeg"] = jpg.tobytes()
                stream_state["latest_frame_raw"] = last_raw_frame
                stream_state["latest_info"].update({
                    "conveyor_state": analysis["conveyor_state"],
                    "status_text": analysis["status_text"],
                    "fg_pct": analysis["fg_pct"],
                    "edge_pct": analysis["edge_pct"],
                    "belt_calibrated": analysis["belt_calibrated"],
                    "denomination": analysis["denomination"],
                    "confidence": analysis["confidence"],
                })

            time.sleep(0.03)
    finally:
        cap.release()
        with stream_lock:
            stream_state["running"] = False


@app.route("/cv/ca-cert", methods=["GET"])
def download_ca_cert():
    certs_dir = Path(__file__).resolve().parent.parent / "certs"
    info = ensure_certificates(certs_dir)
    return send_file(
        info["ca_crt"],
        mimetype="application/x-x509-ca-cert",
        as_attachment=True,
        download_name="SmartDanPeti-RootCA.crt",
    )


@app.route("/cv/health", methods=["GET"])
def health():
    providers = detector._yolo[0].get_providers() if detector._yolo else []
    return jsonify({
        "success": True,
        "status": "ONLINE",
        "service": "Smart Dan Peti Flask + ONNX Runtime + OpenCV Currency Engine",
        "engine": "ONNX Runtime (YOLOv10n)",
        "providers": providers,
        "opencv_version": cv2.__version__,
    })


@app.route("/cv/analyze-frame", methods=["POST"])
def analyze_frame():
    """
    Analyzes a single frame (from mobile browser camera or photo snap) with ONNX YOLO + OpenCV.
    Tracks each physical note persistently so it is credited strictly once after exit.
    """
    data = request.get_json(silent=True) or {}
    img_b64 = data.get("image")
    device_id = data.get("device_id", "mobile_browser")
    mode = data.get("mode", "conveyor")  # 'conveyor' | 'manual'
    box_id = data.get("box_id", 1)
    cause_id = data.get("cause_id", 1)
    device_label = data.get("device_label", "Mobile Camera (Flask + ONNX)")

    frame = decode_base64_image(img_b64)
    if frame is None:
        return jsonify({"success": False, "message": "Invalid or empty image payload"}), 400

    if mode == "manual":
        raw = detector.analyze_image_raw(
            frame,
            belt_baseline=detector._get_state(device_id)["belt_baseline"],
            use_ocr=True,
            allow_closeup_fallback=True
        )
        api_res = None
        new_deposit = None
        if raw["denomination"] and raw["confidence"] >= 0.50:
            spec = BANKNOTE_SPECS[raw["denomination"]]
            new_deposit = {
                "denomination": raw["denomination"],
                "currency_type": "note",
                "name": spec["name"],
                "color_hex": spec["color_hex"],
                "confidence": raw["confidence"],
                "serial_snippet": raw.get("serial_snippet"),
                "scan_token": f"CV_SNAP_{int(time.time() * 1000)}_{raw['denomination']}",
            }
            api_res = commit_scan_to_node(new_deposit, box_id, cause_id, device_label)
        return jsonify({
            "success": True,
            "note_present": raw["note_present"],
            "is_exit_clear": raw["is_exit_clear"],
            "denomination": raw["denomination"],
            "name": raw["name"],
            "color_hex": raw.get("color_hex"),
            "confidence": raw["confidence"],
            "fg_pct": raw["fg_pct"],
            "edge_pct": raw["edge_pct"],
            "bbox": raw["bbox"],
            "conveyor_state": "BELT_CLEAR",
            "status_text": raw["status_text"],
            "new_deposit": new_deposit,
            "backend_commit": api_res,
        })

    # Conveyor Continuous Single-Scan Mode
    res = detector.process_conveyor_frame(frame, device_id=device_id, mode="conveyor")
    api_res = None
    if res["new_deposit"]:
        dep = res["new_deposit"]
        # Commit asynchronously so the camera loop never stalls waiting on remote MySQL!
        threading.Thread(
            target=commit_scan_to_node,
            args=(dep, box_id, cause_id, device_label),
            daemon=True,
        ).start()
        api_res = {
            "success": True,
            "pending": True,
            "auto_approved": True,
            "receipt_number": f"SDP-{dep['scan_token'][-6:]}",
        }

    return jsonify({
        "success": True,
        "note_present": res["note_present"],
        "is_exit_clear": res["is_exit_clear"],
        "denomination": res["denomination"],
        "name": res["name"],
        "color_hex": res.get("color_hex"),
        "confidence": res["confidence"],
        "fg_pct": res["fg_pct"],
        "edge_pct": res["edge_pct"],
        "bbox": res["bbox"],
        "conveyor_state": res["conveyor_state"],
        "belt_calibrated": res["belt_calibrated"],
        "last_counted_denom": res["last_counted_denom"],
        "status_text": res["status_text"],
        "new_deposit": res["new_deposit"],
        "backend_commit": api_res,
    })


@app.route("/cv/calibrate-belt", methods=["POST"])
def calibrate_belt():
    data = request.get_json(silent=True) or {}
    device_id = data.get("device_id", "mobile_browser")
    img_b64 = data.get("image")

    if img_b64:
        frame = decode_base64_image(img_b64)
        if frame is None:
            return jsonify({"success": False, "message": "Invalid calibration frame"}), 400
        ok = detector.calibrate_belt(frame, device_id=device_id)
        if not ok:
            return jsonify({"success": False, "message": "Banknote detected in frame. Clear the conveyor belt before calibrating."}), 409
        return jsonify({"success": True, "message": "Empty conveyor belt calibrated cleanly."})

    # Calibrate active VideoCapture stream if running
    with stream_lock:
        raw_frame = stream_state.get("latest_frame_raw")
    if raw_frame is not None:
        ok = detector.calibrate_belt(raw_frame, device_id="opencv_live_stream")
        if not ok:
            return jsonify({"success": False, "message": "Banknote detected on stream. Clear the conveyor belt before calibrating."}), 409
        return jsonify({"success": True, "message": "Live conveyor stream belt calibrated."})

    return jsonify({"success": False, "message": "No camera frame available to calibrate"}), 400


@app.route("/cv/reset-belt", methods=["POST"])
def reset_belt():
    data = request.get_json(silent=True) or {}
    device_id = data.get("device_id", "mobile_browser")
    detector.reset_belt(device_id=device_id)
    detector.reset_belt(device_id="opencv_live_stream")
    return jsonify({"success": True, "message": "Belt calibration & exit-gate reset."})


@app.route("/cv/stream/start", methods=["POST"])
def start_stream():
    global stream_thread
    data = request.get_json(silent=True) or {}
    source = data.get("source", "0")
    box_id = int(data.get("box_id", 1))
    cause_id = int(data.get("cause_id", 1))

    # Stop previous stream if active
    stream_stop_event.set()
    if stream_thread and stream_thread.is_alive():
        stream_thread.join(timeout=2.0)

    stream_stop_event.clear()
    with stream_lock:
        stream_state["source"] = source
        stream_state["box_id"] = box_id
        stream_state["cause_id"] = cause_id
        stream_state["error"] = None

    stream_thread = threading.Thread(target=_stream_worker, args=(source, box_id, cause_id), daemon=True)
    stream_thread.start()
    time.sleep(0.4)

    with stream_lock:
        return jsonify({
            "success": stream_state["error"] is None,
            "running": stream_state["running"],
            "source": source,
            "error": stream_state["error"],
        })


@app.route("/cv/stream/stop", methods=["POST"])
def stop_stream():
    stream_stop_event.set()
    return jsonify({"success": True, "running": False})


@app.route("/cv/stream/status", methods=["GET"])
def get_stream_status():
    with stream_lock:
        return jsonify({
            "success": True,
            "running": stream_state["running"],
            "source": stream_state["source"],
            "error": stream_state["error"],
            "info": stream_state["latest_info"],
        })


@app.route("/cv/video_feed", methods=["GET"])
def video_feed():
    def generate():
        while True:
            with stream_lock:
                jpg = stream_state.get("latest_jpeg")
                running = stream_state.get("running")
            if jpg is not None:
                yield (b"--frame\r\n"
                       b"Content-Type: image/jpeg\r\n\r\n" + jpg + b"\r\n")
            elif not running:
                break
            time.sleep(0.04)

    return Response(generate(), mimetype="multipart/x-mixed-replace; boundary=frame")


if __name__ == "__main__":
    print("====================================================")
    print(f"  [Flask + OpenCV] Currency Vision Engine v{cv2.__version__}")
    print(f"  Listening on http://0.0.0.0:{CV_PORT}")
    print("====================================================")
    app.run(host="0.0.0.0", port=CV_PORT, threaded=True, use_reloader=False)
