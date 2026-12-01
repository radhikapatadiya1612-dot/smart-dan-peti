import React, { useState, useEffect, useRef, useCallback } from 'react';
import {
  Camera,
  RefreshCw,
  Zap,
  ZapOff,
  Volume2,
  VolumeX,
  CheckCircle2,
  Sparkles,
  ArrowLeft,
  Sliders,
  Radio,
  Crosshair,
  ChevronDown,
  ChevronUp,
  UploadCloud,
  RotateCcw,
  Activity,
  Video,
  Cpu,
  Lock,
  ShieldCheck
} from 'lucide-react';
import { api } from '../api/client';

const BANKNOTE_PROFILES = [
  { denomination: 500, name: '₹500 Note', colorHex: '#3b82f6', borderHex: '#60a5fa', bgBadge: 'rgba(59, 130, 246, 0.22)' },
  { denomination: 200, name: '₹200 Note', colorHex: '#f59e0b', borderHex: '#fbbf24', bgBadge: 'rgba(245, 158, 11, 0.22)' },
  { denomination: 100, name: '₹100 Note', colorHex: '#a855f7', borderHex: '#c084fc', bgBadge: 'rgba(168, 85, 247, 0.22)' },
  { denomination: 50,  name: '₹50 Note',  colorHex: '#06b6d4', borderHex: '#22d3ee', bgBadge: 'rgba(6, 182, 212, 0.22)' },
  { denomination: 20,  name: '₹20 Note',  colorHex: '#84cc16', borderHex: '#a3e635', bgBadge: 'rgba(132, 204, 22, 0.22)' },
  { denomination: 10,  name: '₹10 Note',  colorHex: '#b45309', borderHex: '#d97706', bgBadge: 'rgba(180, 83, 9, 0.22)' },
  { denomination: 5,   name: '₹5 Coin',   colorHex: '#38bdf8', borderHex: '#7dd3fc', bgBadge: 'rgba(56, 189, 248, 0.22)' },
  { denomination: 2,   name: '₹2 Coin',   colorHex: '#94a3b8', borderHex: '#cbd5e1', bgBadge: 'rgba(148, 163, 184, 0.22)' },
  { denomination: 1,   name: '₹1 Coin',   colorHex: '#cbd5e1', borderHex: '#e2e8f0', bgBadge: 'rgba(203, 213, 225, 0.22)' }
];

const PROFILE_BY_DENOM = Object.fromEntries(BANKNOTE_PROFILES.map((p) => [p.denomination, p]));

function playChime(success = true) {
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.connect(gain);
    gain.connect(ctx.destination);

    const now = ctx.currentTime;
    if (success) {
      osc.type = 'sine';
      osc.frequency.setValueAtTime(880, now);
      osc.frequency.exponentialRampToValueAtTime(1320, now + 0.14);
      gain.gain.setValueAtTime(0.32, now);
      gain.gain.exponentialRampToValueAtTime(0.001, now + 0.32);
      osc.start(now);
      osc.stop(now + 0.32);
    } else {
      osc.type = 'triangle';
      osc.frequency.setValueAtTime(300, now);
      osc.frequency.setValueAtTime(240, now + 0.14);
      gain.gain.setValueAtTime(0.22, now);
      gain.gain.exponentialRampToValueAtTime(0.001, now + 0.28);
      osc.start(now);
      osc.stop(now + 0.28);
    }
  } catch (e) {}
}

function triggerHaptic(type = 'success') {
  if (typeof window !== 'undefined' && 'vibrate' in navigator) {
    try {
      if (type === 'success') navigator.vibrate([75, 35, 95]);
      else navigator.vibrate([180]);
    } catch (e) {}
  }
}

export default function MobileCameraScanner({ onBackToDashboard }) {
  // Camera & Stream State
  const [cameraActive, setCameraActive] = useState(false);
  const [ipStreamActive, setIpStreamActive] = useState(false);
  const [ipStreamUrl, setIpStreamUrl] = useState('http://192.168.1.15:8080/video');
  const [showIpStreamForm, setShowIpStreamForm] = useState(false);

  const [facingMode, setFacingMode] = useState('environment');
  const [torchOn, setTorchOn] = useState(false);
  const [soundEnabled, setSoundEnabled] = useState(true);
  const [hapticEnabled, setHapticEnabled] = useState(true);
  const [cameraError, setCameraError] = useState(null);
  const [cvConnected, setCvConnected] = useState(false);

  // Conveyor Continuous Mode defaults to TRUE
  const [conveyorAutoMode, setConveyorAutoMode] = useState(true);
  const [beltCalibrated, setBeltCalibrated] = useState(false);
  const [isCalibratingBelt, setIsCalibratingBelt] = useState(false);
  const [conveyorState, setConveyorState] = useState('BELT_CLEAR');

  // Boxes & Causes
  const [selectedBoxId, setSelectedBoxId] = useState(1);
  const [selectedCauseId, setSelectedCauseId] = useState(1);
  const [boxes, setBoxes] = useState([{ id: 1, name: 'Sanctum Sanctorum Dan Peti' }]);
  const [causes, setCauses] = useState([{ id: 1, name: 'Annadanam - Free Meals for Devotees' }]);

  // Live OpenCV Telemetry
  const [detectedNote, setDetectedNote] = useState(null);
  const [confidenceScore, setConfidenceScore] = useState(0);
  const [detectedBbox, setDetectedBbox] = useState(null);
  const [lastCreditedNote, setLastCreditedNote] = useState(null);
  const [liveDiagnostics, setLiveDiagnostics] = useState({ fgPct: 0, edgePct: 0, status: 'Initializing OpenCV Engine...' });
  const [recentScans, setRecentScans] = useState([]);
  const [totalSessionCount, setTotalSessionCount] = useState(0);
  const [totalSessionAmount, setTotalSessionAmount] = useState(0);
  const [isAnalyzingPhoto, setIsAnalyzingPhoto] = useState(false);
  const [showChromeFlagGuide, setShowChromeFlagGuide] = useState(false);
  const [copiedFlagUrl, setCopiedFlagUrl] = useState(false);
  const [scanBanner, setScanBanner] = useState(null);

  // Refs
  const videoRef = useRef(null);
  const canvasRef = useRef(null);
  const fileInputRef = useRef(null);
  const streamRef = useRef(null);
  const wakeLockRef = useRef(null);
  const deviceIdRef = useRef('MOBILE_OPENCV_' + Math.random().toString(36).slice(2, 7));
  const prevConveyorStateRef = useRef('BELT_CLEAR');
  const bannerTimerRef = useRef(null);

  const isInFlightRef = useRef(false);
  const conveyorAutoModeRef = useRef(conveyorAutoMode);
  const selectedBoxIdRef = useRef(selectedBoxId);
  const selectedCauseIdRef = useRef(selectedCauseId);
  const soundEnabledRef = useRef(soundEnabled);
  const hapticEnabledRef = useRef(hapticEnabled);
  const facingModeRef = useRef(facingMode);

  useEffect(() => { conveyorAutoModeRef.current = conveyorAutoMode; }, [conveyorAutoMode]);
  useEffect(() => { selectedBoxIdRef.current = selectedBoxId; }, [selectedBoxId]);
  useEffect(() => { selectedCauseIdRef.current = selectedCauseId; }, [selectedCauseId]);
  useEffect(() => { soundEnabledRef.current = soundEnabled; }, [soundEnabled]);
  useEffect(() => { hapticEnabledRef.current = hapticEnabled; }, [hapticEnabled]);
  useEffect(() => { facingModeRef.current = facingMode; }, [facingMode]);

  const isSecureOrigin = typeof window !== 'undefined' && (
    window.isSecureContext ||
    window.location.hostname === 'localhost' ||
    window.location.hostname === '127.0.0.1'
  );

  // Load pair info + check Flask OpenCV health
  useEffect(() => {
    async function init() {
      try {
        const [pairRes, cvRes] = await Promise.all([
          api.getScannerPairInfo(),
          api.checkOpenCVHealth()
        ]);
        setCvConnected(!!cvRes?.success);
        if (pairRes?.success) {
          if (pairRes.boxes?.length) {
            setBoxes(pairRes.boxes);
            setSelectedBoxId(pairRes.boxes[0].id);
          }
          if (pairRes.causes?.length) {
            setCauses(pairRes.causes);
            setSelectedCauseId(pairRes.causes[0].id);
          }
          if (pairRes.client_ip) {
            setIpStreamUrl(`http://${pairRes.client_ip}:8080/video`);
          }
        }
      } catch (e) {}
    }
    init();
  }, []);

  // Wake Lock
  useEffect(() => {
    async function reqLock() {
      try {
        if ('wakeLock' in navigator) {
          wakeLockRef.current = await navigator.wakeLock.request('screen');
        }
      } catch (e) {}
    }
    if (cameraActive || ipStreamActive) reqLock();
    return () => {
      if (wakeLockRef.current) {
        wakeLockRef.current.release().catch(() => {});
        wakeLockRef.current = null;
      }
    };
  }, [cameraActive, ipStreamActive]);

  const attachStreamToVideo = useCallback(async (stream) => {
    const video = videoRef.current;
    if (!video) return;
    video.srcObject = stream;
    video.setAttribute('playsinline', 'true');
    video.setAttribute('webkit-playsinline', 'true');
    video.muted = true;

    const handleReady = async () => {
      try { await video.play(); } catch (e) {}
      setCameraActive(true);
      setCameraError(null);
    };

    if (video.readyState >= 1) {
      await handleReady();
    } else {
      video.onloadedmetadata = handleReady;
    }
  }, []);

  const startCamera = useCallback(async (fromUserClick = false) => {
    setCameraError(null);

    if (typeof navigator === 'undefined' || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      if (!isSecureOrigin) {
        setCameraError('INSECURE_CONTEXT');
        if (fromUserClick) {
          setShowIpStreamForm(true);
          setShowChromeFlagGuide(true);
        }
      } else {
        setCameraError('UNSUPPORTED');
      }
      setCameraActive(false);
      return;
    }

    try {
      if (streamRef.current) {
        streamRef.current.getTracks().forEach((t) => t.stop());
        streamRef.current = null;
      }

      let stream = null;
      const attempts = [
        { video: { facingMode: { ideal: facingMode }, width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false },
        { video: { facingMode: { ideal: facingMode } }, audio: false },
        { video: true, audio: false }
      ];

      let lastErr = null;
      for (const constraints of attempts) {
        try {
          stream = await navigator.mediaDevices.getUserMedia(constraints);
          if (stream) break;
        } catch (err) {
          lastErr = err;
        }
      }

      if (!stream) throw lastErr || new Error('Camera unavailable');

      streamRef.current = stream;
      await attachStreamToVideo(stream);
    } catch (err) {
      console.error('Camera start error:', err);
      if (err.name === 'NotAllowedError' || err.name === 'PermissionDeniedError') {
        setCameraError('PERMISSION_DENIED');
      } else if (err.name === 'NotFoundError' || err.name === 'DevicesNotFoundError') {
        setCameraError('NO_CAMERA');
      } else {
        setCameraError(!isSecureOrigin ? 'INSECURE_CONTEXT' : (err.message || 'UNKNOWN'));
      }
      setCameraActive(false);
    }
  }, [facingMode, isSecureOrigin, attachStreamToVideo]);

  const stopCamera = useCallback(() => {
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((track) => track.stop());
      streamRef.current = null;
    }
    setCameraActive(false);
  }, []);

  useEffect(() => {
    startCamera(false);
    return () => stopCamera();
  }, [facingMode]);

  const toggleTorch = async () => {
    if (!streamRef.current) return;
    const track = streamRef.current.getVideoTracks()[0];
    if (track?.getCapabilities && track.getCapabilities().torch) {
      const nextTorch = !torchOn;
      try {
        await track.applyConstraints({ advanced: [{ torch: nextTorch }] });
        setTorchOn(nextTorch);
      } catch (e) {}
    }
  };

  const toggleFacingMode = () => {
    setFacingMode((prev) => (prev === 'environment' ? 'user' : 'environment'));
  };

  // Helper to log a new verified OpenCV deposit to Session Feed (with automatic frontend DB fallback if Flask commit failed)
  const recordOpenCVDepositLog = useCallback(async (deposit, backendCommit) => {
    const spec = PROFILE_BY_DENOM[deposit.denomination];
    if (!spec) return;
    const displayName = deposit.name || spec.name;

    setLastCreditedNote({ ...spec, name: displayName });
    if (bannerTimerRef.current) clearTimeout(bannerTimerRef.current);
    setScanBanner({
      type: 'counted',
      title: `✅ ${displayName} Counted!`,
      subtitle: 'Isse hatayein — next note/coin ke liye belt clear karein',
      colorHex: spec.colorHex
    });
    if (soundEnabledRef.current) playChime(true);
    if (hapticEnabledRef.current) triggerHaptic('success');

    let finalCommit = backendCommit;
    if (!finalCommit?.success) {
      try {
        finalCommit = await api.sendCameraScan({
          denomination: deposit.denomination,
          currency_type: deposit.currency_type || ([1, 2, 5].includes(deposit.denomination) ? 'coin' : 'note'),
          confidence: Math.max(0.88, Number(deposit.confidence) || 0.92),
          box_id: selectedBoxIdRef.current,
          cause_id: selectedCauseIdRef.current,
          device_id: deviceIdRef.current,
          device_label: `Mobile Camera (${facingModeRef.current === 'environment' ? 'Rear' : 'Front'}) + OpenCV`,
          scan_token: deposit.scan_token,
          serial_snippet: deposit.serial_snippet || undefined
        });
      } catch (e) {}
    }

    const synced = finalCommit?.success === true;
    const receipt = finalCommit?.receipt_number || (synced ? 'CREDITED' : 'SYNC-RETRY-FAILED');
    const isAuto = synced && finalCommit?.auto_approved !== false;

    const newLog = {
      id: deposit.scan_token,
      denomination: deposit.denomination,
      name: spec.name,
      amount: deposit.denomination,
      colorHex: spec.colorHex,
      confidence: Math.round((deposit.confidence || 0.9) * 100),
      receiptNumber: receipt,
      status: isAuto ? 'APPROVED' : (synced ? 'PENDING_REVIEW' : 'SYNC_ERROR'),
      time: new Date().toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', second: '2-digit' })
    };

    setRecentScans((prev) => {
      if (prev.some((x) => x.id === newLog.id)) return prev;
      return [newLog, ...prev.slice(0, 29)];
    });
    if (isAuto) {
      setTotalSessionCount((prev) => prev + 1);
      setTotalSessionAmount((prev) => prev + deposit.denomination);
    }
  }, []);

  // Capture JPEG base64 frame preserving native aspect ratio (never squash portrait phone video)
  const captureVideoFrameBase64 = () => {
    const video = videoRef.current;
    const canvas = canvasRef.current;
    if (!video || !canvas || video.readyState < video.HAVE_ENOUGH_DATA) return null;
    const vw = video.videoWidth || 960;
    const vh = video.videoHeight || 540;
    const scale = Math.min(1, 960 / Math.max(vw, vh));
    canvas.width = Math.round(vw * scale);
    canvas.height = Math.round(vh * scale);
    const ctx = canvas.getContext('2d');
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL('image/jpeg', 0.85);
  };

  // High-speed Browser-to-Flask OpenCV Vision Loop (~18 fps when belt clear)
  useEffect(() => {
    if (!cameraActive) return;

    const interval = setInterval(async () => {
      if (isInFlightRef.current) return;
      const b64 = captureVideoFrameBase64();
      if (!b64) return;

      isInFlightRef.current = true;
      try {
        const res = await api.analyzeOpenCVFrame({
          image: b64,
          device_id: deviceIdRef.current,
          mode: conveyorAutoModeRef.current ? 'conveyor' : 'preview',
          box_id: selectedBoxIdRef.current,
          cause_id: selectedCauseIdRef.current,
          device_label: `Mobile Camera (${facingModeRef.current === 'environment' ? 'Rear' : 'Front'}) + OpenCV`
        });

        if (res?.success) {
          const nextState = res.conveyor_state || 'BELT_CLEAR';
          const prevState = prevConveyorStateRef.current;
          prevConveyorStateRef.current = nextState;

          setCvConnected(true);
          setBeltCalibrated(!!res.belt_calibrated);
          setConveyorState(nextState);
          setDetectedBbox(res.bbox || null);
          setLiveDiagnostics({
            fgPct: res.fg_pct || 0,
            edgePct: res.edge_pct || 0,
            status: res.status_text || 'Scanning...'
          });

          if (res.denomination && PROFILE_BY_DENOM[res.denomination]) {
            setDetectedNote(PROFILE_BY_DENOM[res.denomination]);
            setConfidenceScore(res.confidence || 0);
          } else if (nextState !== 'NOTE_LOCKED') {
            setDetectedNote(null);
            setConfidenceScore(0);
          }

          if (nextState === 'BELT_CLEAR') {
            setLastCreditedNote(null);
            if (prevState === 'NOTE_LOCKED') {
              if (bannerTimerRef.current) clearTimeout(bannerTimerRef.current);
              setScanBanner({
                type: 'ready',
                title: '🟢 Ready for Next Note/Coin!',
                subtitle: 'Agla note ya coin camera ke saamne laayein',
                colorHex: '#10b981'
              });
              if (hapticEnabledRef.current) triggerHaptic('light');
              bannerTimerRef.current = setTimeout(() => setScanBanner(null), 2400);
            }
          }

          if (res.new_deposit) {
            recordOpenCVDepositLog(res.new_deposit, res.backend_commit);
          }
        }
      } catch (e) {
        // Ignore transient frame errors
      } finally {
        isInFlightRef.current = false;
      }
    }, 55);

    return () => clearInterval(interval);
  }, [cameraActive, recordOpenCVDepositLog]);

  // Direct Wi-Fi IP Camera Stream -> Flask OpenCV Controls
  const handleStartIpStream = async () => {
    setCameraError(null);
    const res = await api.startOpenCVStream({
      source: ipStreamUrl,
      box_id: selectedBoxId,
      cause_id: selectedCauseId
    });
    if (res?.success && res?.running) {
      setIpStreamActive(true);
      setCvConnected(true);
    } else {
      alert(res?.error || 'Could not open Wi-Fi camera stream. Check the IP Webcam URL or enter 0 for PC webcam.');
    }
  };

  const handleStopIpStream = async () => {
    await api.stopOpenCVStream();
    setIpStreamActive(false);
  };

  // Poll Flask OpenCV Stream Status when IP Stream is running
  useEffect(() => {
    if (!ipStreamActive) return;
    const t = setInterval(async () => {
      try {
        const st = await api.getOpenCVStreamStatus();
        if (st?.success && st.info) {
          setBeltCalibrated(!!st.info.belt_calibrated);
          setConveyorState(st.info.conveyor_state || 'BELT_CLEAR');
          setLiveDiagnostics({
            fgPct: st.info.fg_pct || 0,
            edgePct: st.info.edge_pct || 0,
            status: st.info.status_text || 'Streaming...'
          });
          setTotalSessionCount(st.info.session_count || 0);
          setTotalSessionAmount(st.info.session_amount || 0);
          if (Array.isArray(st.info.recent_scans)) {
            setRecentScans(st.info.recent_scans);
          }
        }
      } catch (e) {}
    }, 1000);
    return () => clearInterval(t);
  }, [ipStreamActive]);

  // Calibrate Empty Belt in Flask + OpenCV
  const handleCalibrateEmptyBelt = async () => {
    setIsCalibratingBelt(true);
    try {
      if (ipStreamActive) {
        const res = await api.calibrateOpenCVBelt({ device_id: 'opencv_live_stream' });
        if (res?.success) setBeltCalibrated(true);
      } else {
        const b64 = captureVideoFrameBase64();
        if (b64) {
          const res = await api.calibrateOpenCVBelt({ image: b64, device_id: deviceIdRef.current });
          if (res?.success) setBeltCalibrated(true);
        }
      }
      if (soundEnabled) playChime(true);
    } finally {
      setTimeout(() => setIsCalibratingBelt(false), 400);
    }
  };

  const handleResetBeltCalibration = async () => {
    await api.resetOpenCVBelt({ device_id: deviceIdRef.current });
    setBeltCalibrated(false);
    setConveyorState('BELT_CLEAR');
  };

  // Manual 1-Tap Capture -> Flask OpenCV
  const handleManualScanCapture = async () => {
    const b64 = captureVideoFrameBase64();
    if (!b64) return;
    const res = await api.analyzeOpenCVFrame({
      image: b64,
      device_id: deviceIdRef.current,
      mode: 'manual',
      box_id: selectedBoxId,
      cause_id: selectedCauseId,
      device_label: 'Mobile Camera (Manual OpenCV Scan)'
    });
    if (res?.new_deposit) {
      recordOpenCVDepositLog(res.new_deposit, res.backend_commit);
    } else {
      playChime(false);
      alert('OpenCV could not confirm an Indian banknote in frame. Center the note clearly in good light.');
    }
  };

  // Native Mobile Photo Snap -> Flask OpenCV
  const handlePhotoCapture = (e) => {
    const file = e.target.files?.[0];
    if (!file) return;

    setIsAnalyzingPhoto(true);
    const img = new Image();
    const reader = new FileReader();
    reader.onload = (event) => {
      img.onload = async () => {
        const canvas = canvasRef.current;
        if (!canvas) {
          setIsAnalyzingPhoto(false);
          return;
        }
        const nw = img.naturalWidth || 1024;
        const nh = img.naturalHeight || 680;
        const scale = Math.min(1, 1280 / Math.max(nw, nh));
        canvas.width = Math.round(nw * scale);
        canvas.height = Math.round(nh * scale);
        const ctx = canvas.getContext('2d');
        ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
        const b64 = canvas.toDataURL('image/jpeg', 0.88);

        try {
          const res = await api.analyzeOpenCVFrame({
            image: b64,
            device_id: deviceIdRef.current,
            mode: 'manual',
            box_id: selectedBoxId,
            cause_id: selectedCauseId,
            device_label: 'Mobile Photo Capture (OpenCV)'
          });
          setIsAnalyzingPhoto(false);
          if (res?.new_deposit) {
            recordOpenCVDepositLog(res.new_deposit, res.backend_commit);
          } else {
            playChime(false);
            alert('OpenCV could not identify an Indian banknote in the photo. Ensure the note fills the center cleanly with good light.');
          }
        } catch (err) {
          setIsAnalyzingPhoto(false);
          alert('Flask OpenCV backend offline (port 5005). Ensure npm run dev is running.');
        }
      };
      img.src = event.target.result;
    };
    reader.readAsDataURL(file);
    e.target.value = '';
  };

  const handleManualTestDrop = async (denom) => {
    const spec = PROFILE_BY_DENOM[denom];
    if (!spec) return;
    const token = `MANUAL_${Date.now()}_${denom}`;
    const res = await api.sendCameraScan({
      denomination: denom,
      confidence: 0.96,
      box_id: selectedBoxId,
      cause_id: selectedCauseId,
      device_id: deviceIdRef.current,
      device_label: 'Manual Override Entry',
      scan_token: token
    });
    recordOpenCVDepositLog({ denomination: denom, confidence: 0.96, scan_token: token }, res);
  };

  const anyLiveActive = cameraActive || ipStreamActive;

  return (
    <div
      style={{
        minHeight: '100vh',
        background: '#090d16',
        color: '#f8fafc',
        display: 'flex',
        flexDirection: 'column',
        fontFamily: 'system-ui, -apple-system, sans-serif'
      }}
    >
      <canvas ref={canvasRef} style={{ display: 'none' }} />
      <input
        type="file"
        ref={fileInputRef}
        accept="image/*"
        capture="environment"
        style={{ display: 'none' }}
        onChange={handlePhotoCapture}
      />

      {/* Top Header */}
      <header
        style={{
          padding: '12px 16px',
          background: 'rgba(15, 23, 42, 0.92)',
          backdropFilter: 'blur(12px)',
          borderBottom: '1px solid rgba(255, 255, 255, 0.08)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          position: 'sticky',
          top: 0,
          zIndex: 50
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', minWidth: 0, flex: 1 }}>
          {onBackToDashboard && (
            <button
              onClick={onBackToDashboard}
              style={{
                background: 'rgba(255, 255, 255, 0.08)',
                border: 'none',
                color: '#fff',
                padding: '8px',
                borderRadius: '8px',
                cursor: 'pointer',
                flexShrink: 0
              }}
              title="Return to Dashboard"
            >
              <ArrowLeft size={18} />
            </button>
          )}

          <div
            style={{
              width: '34px',
              height: '34px',
              borderRadius: '9px',
              background: 'linear-gradient(135deg, #f59e0b 0%, #d97706 100%)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              color: '#1a1306',
              boxShadow: '0 2px 10px rgba(245, 158, 11, 0.4)',
              flexShrink: 0
            }}
          >
            <Cpu size={18} />
          </div>

          <div style={{ minWidth: 0, flex: 1 }}>
            <div style={{ fontWeight: 800, fontSize: 'clamp(0.8rem, 2.8vw, 0.92rem)', display: 'flex', alignItems: 'center', gap: '6px' }}>
              <span style={{ whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>Conveyor Scanner</span>
              <span
                style={{
                  background: anyLiveActive ? 'rgba(16, 185, 129, 0.2)' : 'rgba(239, 68, 68, 0.2)',
                  color: anyLiveActive ? '#10b981' : '#ef4444',
                  fontSize: '0.6rem',
                  fontWeight: 800,
                  padding: '2px 7px',
                  borderRadius: '999px',
                  border: `1px solid ${anyLiveActive ? 'rgba(16, 185, 129, 0.4)' : 'rgba(239, 68, 68, 0.4)'}`,
                  flexShrink: 0,
                  whiteSpace: 'nowrap'
                }}
              >
                {anyLiveActive ? 'LIVE CV' : 'STANDBY'}
              </span>
            </div>
            <div style={{ fontSize: '0.66rem', color: cvConnected ? '#34d399' : '#94a3b8', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
              {cvConnected ? 'Flask + OpenCV Engine Connected ✓' : 'Local Wi-Fi • No Tunnels'}
            </div>
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexShrink: 0 }}>
          <button
            onClick={() => setSoundEnabled(!soundEnabled)}
            style={{
              background: soundEnabled ? 'rgba(245, 158, 11, 0.15)' : 'rgba(255, 255, 255, 0.06)',
              border: '1px solid rgba(255, 255, 255, 0.1)',
              color: soundEnabled ? '#f59e0b' : '#64748b',
              padding: '7px',
              borderRadius: '8px',
              cursor: 'pointer'
            }}
          >
            {soundEnabled ? <Volume2 size={17} /> : <VolumeX size={17} />}
          </button>

          <button
            onClick={toggleFacingMode}
            style={{
              background: 'rgba(255, 255, 255, 0.06)',
              border: '1px solid rgba(255, 255, 255, 0.1)',
              color: '#cbd5e1',
              padding: '7px',
              borderRadius: '8px',
              cursor: 'pointer'
            }}
          >
            <RefreshCw size={17} />
          </button>

          <button
            onClick={toggleTorch}
            style={{
              background: torchOn ? 'rgba(245, 158, 11, 0.25)' : 'rgba(255, 255, 255, 0.06)',
              border: '1px solid rgba(255, 255, 255, 0.1)',
              color: torchOn ? '#fbbf24' : '#64748b',
              padding: '7px',
              borderRadius: '8px',
              cursor: 'pointer'
            }}
          >
            {torchOn ? <Zap size={17} /> : <ZapOff size={17} />}
          </button>
        </div>
      </header>

      {/* Main Content */}
      <div style={{ flex: 1, display: 'flex', flexDirection: 'column', padding: '14px', gap: '12px', maxWidth: '680px', margin: '0 auto', width: '100%' }}>

        {/* Box & Cause Selection */}
        <div
          className="scanner-selector-grid"
          style={{
            background: 'rgba(30, 41, 59, 0.6)',
            borderRadius: '14px',
            border: '1px solid rgba(255, 255, 255, 0.08)',
            padding: '10px 14px',
            gap: '10px'
          }}
        >
          <div style={{ minWidth: 0 }}>
            <label style={{ fontSize: '0.68rem', color: '#94a3b8', fontWeight: 700, display: 'block', marginBottom: '4px' }}>
              TARGET DAN PETI
            </label>
            <select
              value={selectedBoxId}
              onChange={(e) => setSelectedBoxId(Number(e.target.value))}
              style={{
                width: '100%',
                background: '#0f172a',
                border: '1px solid rgba(255, 255, 255, 0.12)',
                color: '#fff',
                padding: '6px 8px',
                borderRadius: '8px',
                fontSize: '0.8rem',
                fontWeight: 600
              }}
            >
              {boxes.map((b) => (
                <option key={b.id} value={b.id}>{b.name}</option>
              ))}
            </select>
          </div>

          <div style={{ minWidth: 0 }}>
            <label style={{ fontSize: '0.68rem', color: '#94a3b8', fontWeight: 700, display: 'block', marginBottom: '4px' }}>
              CHARITY FUND
            </label>
            <select
              value={selectedCauseId}
              onChange={(e) => setSelectedCauseId(Number(e.target.value))}
              style={{
                width: '100%',
                background: '#0f172a',
                border: '1px solid rgba(255, 255, 255, 0.12)',
                color: '#fff',
                padding: '6px 8px',
                borderRadius: '8px',
                fontSize: '0.8rem',
                fontWeight: 600
              }}
            >
              {causes.map((c) => (
                <option key={c.id} value={c.id}>{c.name}</option>
              ))}
            </select>
          </div>
        </div>

        {/* Mode Toggle */}
        <div
          style={{
            background: 'rgba(15, 23, 42, 0.75)',
            border: '1px solid rgba(255, 255, 255, 0.1)',
            borderRadius: '12px',
            padding: '4px',
            display: 'flex',
            flexWrap: 'wrap',
            gap: '6px'
          }}
        >
          <button
            onClick={() => setConveyorAutoMode(true)}
            style={{
              flex: '1 1 140px',
              padding: '8px',
              borderRadius: '9px',
              border: 'none',
              background: conveyorAutoMode ? '#10b981' : 'transparent',
              color: conveyorAutoMode ? '#fff' : '#94a3b8',
              fontWeight: 800,
              fontSize: 'clamp(0.74rem, 2.6vw, 0.8rem)',
              cursor: 'pointer',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              gap: '6px'
            }}
          >
            <Sparkles size={15} style={{ flexShrink: 0 }} />
            <span>Conveyor Auto-Count (Once)</span>
          </button>

          <button
            onClick={() => setConveyorAutoMode(false)}
            style={{
              flex: '1 1 110px',
              padding: '8px',
              borderRadius: '9px',
              border: 'none',
              background: !conveyorAutoMode ? '#f59e0b' : 'transparent',
              color: !conveyorAutoMode ? '#1a1306' : '#94a3b8',
              fontWeight: 800,
              fontSize: 'clamp(0.74rem, 2.6vw, 0.8rem)',
              cursor: 'pointer',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              gap: '6px'
            }}
          >
            <Crosshair size={15} style={{ flexShrink: 0 }} />
            <span>Manual 1-Tap</span>
          </button>
        </div>

        {/* Viewfinder Container */}
        <div
          className="scanner-viewfinder"
          style={{
            position: 'relative',
            width: '100%',
            background: '#000',
            borderRadius: '20px',
            overflow: 'hidden',
            border: `2px solid ${
              conveyorState === 'NOTE_LOCKED'
                ? '#10b981'
                : detectedNote
                  ? detectedNote.colorHex
                  : 'rgba(255, 255, 255, 0.12)'
            }`,
            boxShadow: '0 8px 30px rgba(0, 0, 0, 0.6)'
          }}
        >
          {/* Always-mounted Live Browser Video Element */}
          <video
            ref={videoRef}
            playsInline
            webkit-playsinline="true"
            muted
            autoPlay
            style={{
              position: 'absolute',
              inset: 0,
              width: '100%',
              height: '100%',
              objectFit: 'cover',
              opacity: cameraActive && !ipStreamActive ? 1 : 0,
              pointerEvents: 'none',
              transform: facingMode === 'user' ? 'scaleX(-1)' : 'none'
            }}
          />

          {/* If OpenCV Wi-Fi IP Stream is Active */}
          {ipStreamActive ? (
            <div style={{ position: 'relative', width: '100%', height: '100%', minHeight: 'inherit' }}>
              <img
                src={`/cv/video_feed?t=${Date.now()}`}
                alt="OpenCV Conveyor Stream"
                style={{ width: '100%', height: '100%', objectFit: 'contain', background: '#000' }}
              />
              <button
                onClick={handleStopIpStream}
                style={{
                  position: 'absolute',
                  bottom: '12px',
                  left: '12px',
                  background: '#ef4444',
                  color: '#fff',
                  border: 'none',
                  padding: '6px 12px',
                  borderRadius: '8px',
                  fontWeight: 800,
                  fontSize: '0.75rem',
                  cursor: 'pointer'
                }}
              >
                Stop Wi-Fi Stream
              </button>
            </div>
          ) : cameraActive ? (
            <>
              {/* Live OpenCV Detected Contour Bounding Box Overlay */}
              {detectedBbox && (
                <div
                  style={{
                    position: 'absolute',
                    left: `${(detectedBbox[0] / 480) * 100}%`,
                    top: `${(detectedBbox[1] / 270) * 100}%`,
                    width: `${(detectedBbox[2] / 480) * 100}%`,
                    height: `${(detectedBbox[3] / 270) * 100}%`,
                    border: `3px solid ${conveyorState === 'NOTE_LOCKED' ? '#10b981' : (detectedNote?.colorHex || '#34d399')}`,
                    borderRadius: '8px',
                    pointerEvents: 'none',
                    boxShadow: '0 0 18px rgba(16, 185, 129, 0.5)',
                    transition: 'all 0.08s linear'
                  }}
                />
              )}

              {/* Wide Conveyor Belt Capture Gate (92% width x 82% height — no tight alignment needed!) */}
              <div
                style={{
                  position: 'absolute',
                  inset: 0,
                  pointerEvents: 'none',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center'
                }}
              >
                <div
                  style={{
                    width: '92%',
                    height: '82%',
                    borderRadius: '16px',
                    border: `2px ${conveyorState === 'NOTE_LOCKED' ? 'solid #10b981' : 'dashed rgba(255, 255, 255, 0.45)'}`,
                    boxShadow: '0 0 0 9999px rgba(0, 0, 0, 0.14)',
                    position: 'relative'
                  }}
                >
                  {conveyorState === 'BELT_CLEAR' && (
                    <div
                      style={{
                        position: 'absolute',
                        left: 0,
                        right: 0,
                        height: '2px',
                        background: 'linear-gradient(90deg, transparent 0%, #10b981 50%, transparent 100%)',
                        boxShadow: '0 0 10px #10b981',
                        animation: 'scanLaser 1.8s ease-in-out infinite'
                      }}
                    />
                  )}

                  <div
                    style={{
                      position: 'absolute',
                      bottom: '-24px',
                      left: '50%',
                      transform: 'translateX(-50%)',
                      fontSize: '0.68rem',
                      fontWeight: 700,
                      color: conveyorState === 'NOTE_LOCKED' ? '#34d399' : '#fff',
                      whiteSpace: 'nowrap',
                      textShadow: '0 2px 4px rgba(0,0,0,0.9)'
                    }}
                  >
                    {conveyorState === 'NOTE_LOCKED'
                      ? '🔒 COUNTED ONCE — Waiting for belt to clear'
                      : 'OpenCV Conveyor Scan Gate'}
                  </div>
                </div>
              </div>

              {/* Note-to-Note Transition Notification Banner */}
              {scanBanner && (
                <div
                  style={{
                    position: 'absolute',
                    bottom: '16px',
                    left: '50%',
                    transform: 'translateX(-50%)',
                    zIndex: 20,
                    width: '88%',
                    maxWidth: '380px',
                    background: scanBanner.type === 'counted'
                      ? 'rgba(6, 78, 59, 0.94)'
                      : 'rgba(15, 23, 42, 0.94)',
                    border: `2px solid ${scanBanner.colorHex || '#10b981'}`,
                    borderRadius: '14px',
                    padding: '10px 14px',
                    boxShadow: '0 10px 28px rgba(0, 0, 0, 0.65)',
                    textAlign: 'center',
                    pointerEvents: 'none',
                    backdropFilter: 'blur(8px)'
                  }}
                >
                  <div style={{ fontSize: '0.92rem', fontWeight: 900, color: '#fff' }}>
                    {scanBanner.title}
                  </div>
                  <div style={{ fontSize: '0.72rem', fontWeight: 600, color: '#d1fae5', marginTop: '2px' }}>
                    {scanBanner.subtitle}
                  </div>
                </div>
              )}

              {/* Status & Total Header Pills */}
              <div
                style={{
                  position: 'absolute',
                  top: '12px',
                  left: '12px',
                  right: '12px',
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  gap: '8px'
                }}
              >
                <div
                  style={{
                    background: 'rgba(0, 0, 0, 0.78)',
                    backdropFilter: 'blur(8px)',
                    border: '1px solid rgba(255, 255, 255, 0.16)',
                    padding: '4px 10px',
                    borderRadius: '999px',
                    fontSize: '0.7rem',
                    fontWeight: 700,
                    display: 'flex',
                    alignItems: 'center',
                    gap: '6px',
                    minWidth: 0,
                    maxWidth: '64%'
                  }}
                >
                  <Activity size={13} color={conveyorState === 'NOTE_LOCKED' ? '#10b981' : '#f59e0b'} style={{ flexShrink: 0 }} />
                  <span style={{ whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{liveDiagnostics.status}</span>
                </div>

                <div
                  style={{
                    background: 'rgba(16, 185, 129, 0.25)',
                    backdropFilter: 'blur(8px)',
                    border: '1px solid rgba(16, 185, 129, 0.45)',
                    color: '#34d399',
                    padding: '4px 12px',
                    borderRadius: '999px',
                    fontSize: '0.78rem',
                    fontWeight: 800,
                    flexShrink: 0,
                    whiteSpace: 'nowrap'
                  }}
                >
                  ₹{totalSessionAmount.toLocaleString()} ({totalSessionCount})
                </div>
              </div>

              {conveyorState === 'NOTE_LOCKED' && lastCreditedNote && (
                <div
                  style={{
                    position: 'absolute',
                    top: '52px',
                    left: '50%',
                    transform: 'translateX(-50%)',
                    background: 'rgba(16, 185, 129, 0.95)',
                    color: '#fff',
                    padding: '8px 18px',
                    borderRadius: '999px',
                    display: 'flex',
                    alignItems: 'center',
                    gap: '8px',
                    fontWeight: 900,
                    fontSize: '0.9rem',
                    boxShadow: '0 4px 18px rgba(16, 185, 129, 0.5)',
                    whiteSpace: 'nowrap'
                  }}
                >
                  <CheckCircle2 size={18} />
                  <span>+ ₹{lastCreditedNote.denomination} COUNTED ONCE!</span>
                </div>
              )}

              <div
                style={{
                  position: 'absolute',
                  bottom: '8px',
                  right: '10px',
                  background: 'rgba(0, 0, 0, 0.65)',
                  padding: '2px 8px',
                  borderRadius: '6px',
                  fontSize: '0.62rem',
                  color: '#94a3b8'
                }}
              >
                OpenCV FG: {liveDiagnostics.fgPct}% • Canny: {liveDiagnostics.edgePct}% {beltCalibrated ? '• Belt Calibrated ✓' : ''}
              </div>
            </>
          ) : (
            /* Tunnel-Free Standby / Local Wi-Fi Camera Options */
            <div
              style={{
                position: 'relative',
                zIndex: 2,
                padding: '20px 16px',
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                justifyContent: 'center',
                textAlign: 'center',
                gap: '10px'
              }}
            >
              {isAnalyzingPhoto ? (
                <div style={{ padding: '40px 0', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '10px' }}>
                  <RefreshCw size={34} color="#10b981" />
                  <div style={{ fontWeight: 800, color: '#10b981' }}>OpenCV Analyzing Banknote...</div>
                </div>
              ) : (
                <>
                  <div
                    style={{
                      width: '54px',
                      height: '54px',
                      borderRadius: '16px',
                      background: 'rgba(16, 185, 129, 0.15)',
                      border: '2px solid rgba(16, 185, 129, 0.4)',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      color: '#10b981'
                    }}
                  >
                    <Camera size={26} />
                  </div>

                  <div>
                    <div style={{ fontWeight: 800, fontSize: '1.02rem', color: '#fff' }}>
                      {window.location.protocol === 'http:' && window.location.hostname !== 'localhost' && window.location.hostname !== '127.0.0.1'
                        ? 'HTTPS Required for Continuous Scanning'
                        : cameraError === 'PERMISSION_DENIED'
                          ? 'Trust SSL Certificate & Allow Camera'
                          : 'Start Continuous Conveyor Camera (HTTPS)'}
                    </div>
                    <div style={{ fontSize: '0.74rem', color: '#94a3b8', marginTop: '3px' }}>
                      {window.location.protocol === 'http:' && window.location.hostname !== 'localhost' && window.location.hostname !== '127.0.0.1'
                        ? 'Switch to our secure HTTPS page below so your phone camera can run continuously.'
                        : cameraError === 'PERMISSION_DENIED'
                          ? 'Chrome blocks live camera until SmartDanPeti-RootCA.crt is trusted (1-time install below) or Camera is set to Allow.'
                          : 'Tap below to allow live rear camera for continuous conveyor banknote counting.'}
                    </div>
                  </div>

                  {window.location.protocol === 'http:' && window.location.hostname !== 'localhost' && window.location.hostname !== '127.0.0.1' ? (
                    <a
                      href={`https://${window.location.hostname}:5174/scanner`}
                      style={{
                        background: 'linear-gradient(135deg, #10b981 0%, #059669 100%)',
                        color: '#fff',
                        textDecoration: 'none',
                        padding: '13px 20px',
                        borderRadius: '12px',
                        fontWeight: 900,
                        fontSize: '0.94rem',
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'center',
                        gap: '8px',
                        width: '100%',
                        maxWidth: '350px',
                        boxShadow: '0 4px 18px rgba(16, 185, 129, 0.4)'
                      }}
                    >
                      <Lock size={18} />
                      <span>OPEN SECURE HTTPS SCANNER</span>
                    </a>
                  ) : (
                    <button
                      onClick={() => startCamera(true)}
                      style={{
                        background: 'linear-gradient(135deg, #10b981 0%, #059669 100%)',
                        color: '#fff',
                        border: 'none',
                        padding: '13px 20px',
                        borderRadius: '12px',
                        fontWeight: 900,
                        fontSize: '0.94rem',
                        cursor: 'pointer',
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'center',
                        gap: '8px',
                        width: '100%',
                        maxWidth: '350px',
                        boxShadow: '0 4px 18px rgba(16, 185, 129, 0.4)'
                      }}
                    >
                      <Radio size={18} />
                      <span>ALLOW & START CONTINUOUS CAMERA</span>
                    </button>
                  )}

                  {/* 1-Tap Local SSL Root CA Certificate Installer (fixes untrusted-cert camera blocks on Android/iOS!) */}
                  {(cameraError === 'PERMISSION_DENIED' || cameraError === 'INSECURE_CONTEXT' || cameraError) && (
                    <div
                      style={{
                        background: 'rgba(16, 185, 129, 0.1)',
                        border: '1px solid rgba(16, 185, 129, 0.35)',
                        borderRadius: '12px',
                        padding: '10px 12px',
                        width: '100%',
                        maxWidth: '350px',
                        textAlign: 'left',
                        fontSize: '0.71rem',
                        color: '#d1fae5',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: '6px'
                      }}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontWeight: 800, color: '#34d399' }}>
                        <ShieldCheck size={15} />
                        <span>1-Time SSL Trust (Required if Camera is Blocked)</span>
                      </div>
                      <div>
                        1. Tap below to download <strong>SmartDanPeti-RootCA.crt</strong>.<br />
                        2. On Android: <strong>Settings &rarr; Security &rarr; Install a certificate &rarr; CA certificate</strong>.<br />
                        3. Re-open this HTTPS URL — padlock turns secure and camera starts automatically!
                      </div>
                      <a
                        href={`http://${window.location.hostname}:5005/cv/ca-cert`}
                        style={{
                          background: '#059669',
                          color: '#fff',
                          textDecoration: 'none',
                          padding: '8px 12px',
                          borderRadius: '8px',
                          fontWeight: 800,
                          fontSize: '0.76rem',
                          textAlign: 'center',
                          marginTop: '2px'
                        }}
                      >
                        Download SSL Certificate (SmartDanPeti-RootCA.crt)
                      </a>
                    </div>
                  )}

                  {/* OPTION 2: Native Hardware Camera Photo -> OpenCV */}
                  <button
                    onClick={() => fileInputRef.current?.click()}
                    style={{
                      background: 'rgba(245, 158, 11, 0.14)',
                      border: '1px solid rgba(245, 158, 11, 0.4)',
                      color: '#fbbf24',
                      padding: '10px 18px',
                      borderRadius: '10px',
                      fontWeight: 800,
                      fontSize: '0.82rem',
                      cursor: 'pointer',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      gap: '7px',
                      width: '100%',
                      maxWidth: '350px'
                    }}
                  >
                    <Camera size={17} />
                    <span>📸 Snap Single Note Photo (OpenCV)</span>
                  </button>

                  {/* OPTION 3: Wi-Fi IP Camera -> Flask OpenCV Live Stream */}
                  <button
                    onClick={() => setShowIpStreamForm(!showIpStreamForm)}
                    style={{
                      background: 'rgba(59, 130, 246, 0.16)',
                      border: '1px solid rgba(59, 130, 246, 0.4)',
                      color: '#60a5fa',
                      padding: '10px 18px',
                      borderRadius: '10px',
                      fontWeight: 800,
                      fontSize: '0.82rem',
                      cursor: 'pointer',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      gap: '7px',
                      width: '100%',
                      maxWidth: '350px'
                    }}
                  >
                    <Video size={17} />
                    <span>Connect Continuous Wi-Fi IP Camera (OpenCV)</span>
                  </button>

                  {showIpStreamForm && (
                    <div
                      style={{
                        background: 'rgba(15, 23, 42, 0.92)',
                        border: '1px solid rgba(59, 130, 246, 0.35)',
                        borderRadius: '12px',
                        padding: '12px',
                        width: '100%',
                        maxWidth: '350px',
                        textAlign: 'left',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: '8px'
                      }}
                    >
                      <div style={{ fontSize: '0.72rem', color: '#93c5fd', fontWeight: 700 }}>
                        Run "IP Webcam" app on Android (or enter 0 for PC webcam):
                      </div>
                      <input
                        type="text"
                        value={ipStreamUrl}
                        onChange={(e) => setIpStreamUrl(e.target.value)}
                        style={{
                          width: '100%',
                          background: '#090d16',
                          border: '1px solid rgba(255, 255, 255, 0.15)',
                          color: '#fff',
                          padding: '7px 10px',
                          borderRadius: '8px',
                          fontSize: '0.78rem',
                          fontFamily: 'monospace'
                        }}
                      />
                      <button
                        onClick={handleStartIpStream}
                        style={{
                          background: '#3b82f6',
                          color: '#fff',
                          border: 'none',
                          padding: '9px',
                          borderRadius: '8px',
                          fontWeight: 800,
                          fontSize: '0.8rem',
                          cursor: 'pointer'
                        }}
                      >
                        Start 30fps Conveyor Stream Now
                      </button>
                    </div>
                  )}

                  <button
                    onClick={() => setShowChromeFlagGuide(!showChromeFlagGuide)}
                    style={{
                      background: 'transparent',
                      border: 'none',
                      color: '#94a3b8',
                      fontSize: '0.7rem',
                      cursor: 'pointer',
                      display: 'flex',
                      alignItems: 'center',
                      gap: '4px',
                      textDecoration: 'underline'
                    }}
                  >
                    <span>{showChromeFlagGuide ? 'Hide Chrome Setup' : 'How to enable In-Browser Camera on Local Wi-Fi (1-Time Flag)'}</span>
                    {showChromeFlagGuide ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
                  </button>

                  {showChromeFlagGuide && (
                    <div
                      style={{
                        background: 'rgba(15, 23, 42, 0.92)',
                        border: '1px solid rgba(255, 255, 255, 0.12)',
                        borderRadius: '10px',
                        padding: '10px',
                        fontSize: '0.7rem',
                        color: '#cbd5e1',
                        textAlign: 'left',
                        maxWidth: '350px',
                        width: '100%',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: '5px'
                      }}
                    >
                      <div>1. Open in Mobile Chrome: <code style={{ color: '#60a5fa' }}>chrome://flags/#unsafely-treat-insecure-origin-as-secure</code></div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                        <span>2. Add:</span>
                        <code style={{ color: '#10b981', flex: 1 }}>{window.location.origin}</code>
                        <button
                          onClick={() => {
                            navigator.clipboard.writeText(window.location.origin);
                            setCopiedFlagUrl(true);
                            setTimeout(() => setCopiedFlagUrl(false), 1800);
                          }}
                          style={{ background: '#334155', color: '#fff', border: 'none', padding: '2px 7px', borderRadius: '4px', fontSize: '0.65rem' }}
                        >
                          {copiedFlagUrl ? 'Copied' : 'Copy'}
                        </button>
                      </div>
                      <div>3. Set <strong>Enabled</strong> &rarr; Tap <strong>Relaunch</strong>. Camera will auto-open every time!</div>
                    </div>
                  )}
                </>
              )}
            </div>
          )}
        </div>

        {/* Belt Calibration & Quick Actions */}
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
          <button
            onClick={handleCalibrateEmptyBelt}
            disabled={!anyLiveActive || isCalibratingBelt}
            style={{
              flex: '1 1 150px',
              background: beltCalibrated ? 'rgba(16, 185, 129, 0.16)' : 'rgba(245, 158, 11, 0.15)',
              border: `1px solid ${beltCalibrated ? 'rgba(16, 185, 129, 0.45)' : 'rgba(245, 158, 11, 0.4)'}`,
              color: beltCalibrated ? '#34d399' : '#fbbf24',
              padding: '10px',
              borderRadius: '10px',
              fontWeight: 800,
              fontSize: '0.78rem',
              cursor: anyLiveActive ? 'pointer' : 'not-allowed',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              gap: '6px'
            }}
          >
            <Sliders size={15} />
            <span>{isCalibratingBelt ? 'Calibrating...' : beltCalibrated ? 'Re-Calibrate Belt' : 'Calibrate Empty Belt'}</span>
          </button>

          {beltCalibrated && (
            <button
              onClick={handleResetBeltCalibration}
              style={{
                flex: '0 0 auto',
                background: 'rgba(255, 255, 255, 0.06)',
                border: '1px solid rgba(255, 255, 255, 0.12)',
                color: '#cbd5e1',
                padding: '10px',
                borderRadius: '10px',
                cursor: 'pointer'
              }}
              title="Reset Calibration"
            >
              <RotateCcw size={15} />
            </button>
          )}

          {!conveyorAutoMode && cameraActive ? (
            <button
              onClick={handleManualScanCapture}
              style={{
                flex: '1 1 150px',
                background: 'linear-gradient(135deg, #f59e0b 0%, #d97706 100%)',
                border: 'none',
                color: '#1a1306',
                padding: '10px',
                borderRadius: '10px',
                fontWeight: 900,
                fontSize: '0.82rem',
                cursor: 'pointer',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                gap: '6px'
              }}
            >
              <Crosshair size={16} />
              <span>SCAN NOTE NOW</span>
            </button>
          ) : (
            <button
              onClick={() => fileInputRef.current?.click()}
              style={{
                flex: '1 1 150px',
                background: 'rgba(59, 130, 246, 0.15)',
                border: '1px solid rgba(59, 130, 246, 0.35)',
                color: '#60a5fa',
                padding: '10px',
                borderRadius: '10px',
                fontWeight: 700,
                fontSize: '0.78rem',
                cursor: 'pointer',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                gap: '6px'
              }}
            >
              <UploadCloud size={15} />
              <span>Snap Photo (OpenCV)</span>
            </button>
          )}
        </div>

        {/* Manual Test Drops */}
        <div
          style={{
            background: 'rgba(30, 41, 59, 0.4)',
            borderRadius: '14px',
            border: '1px solid rgba(255, 255, 255, 0.08)',
            padding: '10px 12px'
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px', flexWrap: 'wrap', gap: '4px' }}>
            <span style={{ fontSize: '0.72rem', fontWeight: 700, color: '#94a3b8' }}>
              MANUAL OVERRIDE / TEST DROP
            </span>
            <span style={{ fontSize: '0.66rem', color: '#f59e0b', fontWeight: 600 }}>
              1-Tap Credit
            </span>
          </div>

          <div className="scanner-quick-grid" style={{ gap: '6px' }}>
            {BANKNOTE_PROFILES.map((spec) => (
              <button
                key={spec.denomination}
                onClick={() => handleManualTestDrop(spec.denomination)}
                style={{
                  background: spec.bgBadge,
                  border: `1px solid ${spec.borderHex}`,
                  color: '#fff',
                  padding: '6px 2px',
                  borderRadius: '8px',
                  fontWeight: 800,
                  fontSize: '0.8rem',
                  cursor: 'pointer',
                  display: 'flex',
                  flexDirection: 'column',
                  alignItems: 'center',
                  gap: '1px'
                }}
              >
                <span>₹{spec.denomination}</span>
                <span style={{ fontSize: '0.56rem', opacity: 0.75 }}>Add</span>
              </button>
            ))}
          </div>
        </div>

        {/* Live Session Feed */}
        <div
          style={{
            background: 'rgba(30, 41, 59, 0.4)',
            borderRadius: '14px',
            border: '1px solid rgba(255, 255, 255, 0.08)',
            padding: '12px 14px',
            flex: 1
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
            <span style={{ fontSize: '0.74rem', fontWeight: 700, color: '#94a3b8' }}>
              OPENCV CONVEYOR LOG
            </span>
            <span style={{ fontSize: '0.72rem', color: '#10b981', fontWeight: 700 }}>
              {totalSessionCount} notes • ₹{totalSessionAmount.toLocaleString()}
            </span>
          </div>

          {recentScans.length === 0 ? (
            <div style={{ padding: '16px 0', textAlign: 'center', color: '#64748b', fontSize: '0.78rem' }}>
              No notes counted yet. Feed banknotes across the conveyor scan gate or snap a photo.
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', maxHeight: '200px', overflowY: 'auto' }}>
              {recentScans.map((scan) => (
                <div
                  key={scan.id}
                  style={{
                    background: 'rgba(15, 23, 42, 0.6)',
                    border: '1px solid rgba(255, 255, 255, 0.06)',
                    borderRadius: '10px',
                    padding: '8px 10px',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between'
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                    <div
                      style={{
                        padding: '4px 8px',
                        borderRadius: '6px',
                        background: scan.colorHex + '22',
                        border: `1px solid ${scan.colorHex}55`,
                        color: scan.colorHex,
                        fontWeight: 800,
                        fontSize: '0.84rem'
                      }}
                    >
                      ₹{scan.amount}
                    </div>
                    <div>
                      <div style={{ fontSize: '0.78rem', fontWeight: 700 }}>{scan.name}</div>
                      <div style={{ fontSize: '0.66rem', color: '#94a3b8' }}>
                        OpenCV Match: {scan.confidence}% • {scan.receiptNumber}
                      </div>
                    </div>
                  </div>

                  <div style={{ textAlign: 'right' }}>
                    <span
                      style={{
                        fontSize: '0.62rem',
                        fontWeight: 800,
                        padding: '2px 6px',
                        borderRadius: '4px',
                        background: 'rgba(16, 185, 129, 0.2)',
                        color: '#10b981',
                        display: 'inline-block',
                        marginBottom: '2px'
                      }}
                    >
                      COUNTED ONCE
                    </span>
                    <div style={{ fontSize: '0.66rem', color: '#64748b' }}>{scan.time}</div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      <style>{`
        @keyframes scanLaser {
          0% { top: 0%; opacity: 0.3; }
          50% { top: 96%; opacity: 1; }
          100% { top: 0%; opacity: 0.3; }
        }
      `}</style>
    </div>
  );
}
