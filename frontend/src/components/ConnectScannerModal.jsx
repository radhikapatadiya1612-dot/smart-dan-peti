import React, { useState, useEffect } from 'react';
import {
  Smartphone,
  Copy,
  Check,
  X,
  Camera,
  Radio,
  Wifi,
  Sparkles,
  Info,
  Cpu,
  Video,
  ShieldCheck,
  Lock
} from 'lucide-react';
import { api } from '../api/client';

export default function ConnectScannerModal({ isOpen, onClose, onLaunchLocalScanner }) {
  const [pairInfo, setPairInfo] = useState(null);
  const [cvHealth, setCvHealth] = useState(null);
  const [loading, setLoading] = useState(true);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState(null);

  // Optional Direct OpenCV Stream (Phone IP Webcam app or USB Camera)
  const [streamSource, setStreamSource] = useState('0');
  const [streamRunning, setStreamRunning] = useState(false);
  const [streamStatusText, setStreamStatusText] = useState('');
  const [streamErr, setStreamErr] = useState('');

  useEffect(() => {
    if (!isOpen) return;

    let isMounted = true;
    async function fetchPairInfo() {
      setLoading(true);
      setError(null);
      try {
        const [res, cvRes, stRes] = await Promise.all([
          api.getScannerPairInfo(),
          api.checkOpenCVHealth(),
          api.getOpenCVStreamStatus()
        ]);
        if (isMounted) {
          if (res?.success) {
            setPairInfo(res);
          } else {
            setError(res?.message || 'Could not fetch pairing credentials.');
          }
          setCvHealth(cvRes);
          if (stRes?.running) {
            setStreamRunning(true);
            setStreamSource(String(stRes.source || '0'));
            setStreamStatusText(stRes.info?.status_text || 'Running');
          }
          setLoading(false);
        }
      } catch (err) {
        if (isMounted) {
          setError(err.message);
          setLoading(false);
        }
      }
    }

    fetchPairInfo();
    return () => {
      isMounted = false;
    };
  }, [isOpen]);

  // Poll OpenCV stream diagnostics while active
  useEffect(() => {
    if (!isOpen || !streamRunning) return;
    const t = setInterval(async () => {
      try {
        const st = await api.getOpenCVStreamStatus();
        if (st?.success) {
          setStreamRunning(!!st.running);
          setStreamStatusText(st.info?.status_text || '');
          if (st.error) setStreamErr(st.error);
        }
      } catch (e) {}
    }, 1500);
    return () => clearInterval(t);
  }, [isOpen, streamRunning]);

  if (!isOpen) return null;

  const scannerUrl = pairInfo?.local_scanner_url || pairInfo?.scanner_url || `${window.location.origin}/scanner`;

  const copyUrl = () => {
    navigator.clipboard.writeText(scannerUrl);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const handleToggleOpenCVStream = async () => {
    setStreamErr('');
    if (streamRunning) {
      await api.stopOpenCVStream();
      setStreamRunning(false);
      return;
    }
    const res = await api.startOpenCVStream({
      source: streamSource,
      box_id: pairInfo?.default_box_id || 1,
      cause_id: pairInfo?.default_cause_id || 1
    });
    if (res?.success && res?.running) {
      setStreamRunning(true);
    } else {
      setStreamErr(res?.error || 'Could not open video stream. Verify Flask server (port 5005) and camera source.');
    }
  };

  return (
    <div
      style={{
        position: 'fixed',
        inset: 0,
        backgroundColor: 'rgba(15, 23, 42, 0.75)',
        backdropFilter: 'blur(8px)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        zIndex: 100,
        padding: '20px',
        animation: 'fadeIn 0.2s ease-out'
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        style={{
          width: '100%',
          maxWidth: '580px',
          maxHeight: '92vh',
          overflowY: 'auto',
          background: 'var(--card-bg)',
          borderRadius: '24px',
          border: '1px solid var(--border-color)',
          boxShadow: '0 25px 50px -12px rgba(0, 0, 0, 0.45)',
          display: 'flex',
          flexDirection: 'column'
        }}
      >
        {/* Modal Header */}
        <div
          style={{
            padding: 'clamp(14px, 3vw, 18px) clamp(16px, 3vw, 24px)',
            borderBottom: '1px solid var(--border-color)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '10px',
            background: 'var(--bg-subbox)'
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '12px', minWidth: 0, flex: 1 }}>
            <div
              style={{
                width: '40px',
                height: '40px',
                borderRadius: '12px',
                background: 'linear-gradient(135deg, var(--gold-primary) 0%, var(--gold-hover) 100%)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                color: 'var(--gold-btn-text)',
                boxShadow: '0 4px 12px rgba(245, 158, 11, 0.3)',
                flexShrink: 0
              }}
            >
              <Smartphone size={20} />
            </div>
            <div style={{ minWidth: 0 }}>
              <div style={{ fontWeight: 800, fontSize: 'clamp(0.92rem, 2.8vw, 1.08rem)', color: 'var(--text-primary)' }}>
                Connect Camera Scanner (Local Wi-Fi + OpenCV)
              </div>
              <div style={{ fontSize: '0.74rem', color: 'var(--text-gold)', fontWeight: 600 }}>
                100% Local Network • No External Tunnels Required
              </div>
            </div>
          </div>

          <button
            onClick={onClose}
            style={{
              background: 'transparent',
              border: 'none',
              color: 'var(--text-secondary)',
              cursor: 'pointer',
              padding: '6px',
              borderRadius: '8px',
              flexShrink: 0
            }}
          >
            <X size={20} />
          </button>
        </div>

        {/* Modal Body */}
        <div style={{ padding: 'clamp(14px, 3vw, 20px) clamp(14px, 3vw, 24px)', display: 'flex', flexDirection: 'column', gap: '14px' }}>
          {loading ? (
            <div style={{ padding: '40px', textAlign: 'center', color: 'var(--text-secondary)' }}>
              <div style={{ fontSize: '1rem', fontWeight: 600 }}>Preparing Local Wi-Fi QR & Flask OpenCV Engine...</div>
            </div>
          ) : error ? (
            <div style={{ padding: '24px', textAlign: 'center', color: '#ef4444' }}>
              <Info size={28} style={{ marginBottom: '8px' }} />
              <div>{error}</div>
            </div>
          ) : (
            <>
              {/* Flask + OpenCV Status Pill */}
              <div
                style={{
                  background: cvHealth?.success ? 'rgba(16, 185, 129, 0.1)' : 'rgba(239, 68, 68, 0.1)',
                  border: `1px solid ${cvHealth?.success ? 'rgba(16, 185, 129, 0.3)' : 'rgba(239, 68, 68, 0.3)'}`,
                  borderRadius: '12px',
                  padding: '10px 14px',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  flexWrap: 'wrap',
                  gap: '6px',
                  fontSize: '0.78rem'
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <Cpu size={16} color={cvHealth?.success ? 'var(--emerald)' : '#ef4444'} />
                  <span style={{ fontWeight: 700, color: 'var(--text-primary)' }}>
                    Flask + OpenCV Vision Backend:
                  </span>
                </div>
                <span style={{ fontWeight: 800, color: cvHealth?.success ? 'var(--emerald)' : '#ef4444' }}>
                  {cvHealth?.success ? `ONLINE (OpenCV ${cvHealth.opencv_version})` : 'OFFLINE (Check port 5005)'}
                </span>
              </div>

              {/* QR Code Container */}
              <div
                style={{
                  display: 'flex',
                  flexDirection: 'column',
                  alignItems: 'center',
                  background: 'var(--bg-subbox)',
                  padding: 'clamp(12px, 3vw, 18px)',
                  borderRadius: '16px',
                  border: '1px solid var(--border-color)',
                  gap: '12px'
                }}
              >
                {pairInfo?.qr_code && (
                  <div
                    style={{
                      padding: '10px',
                      background: '#fff',
                      borderRadius: '14px',
                      boxShadow: '0 4px 14px rgba(0, 0, 0, 0.1)'
                    }}
                  >
                    <img
                      src={pairInfo.qr_code}
                      alt="Local Wi-Fi Scanner QR Code"
                      style={{ width: 'clamp(140px, 42vw, 180px)', height: 'clamp(140px, 42vw, 180px)', display: 'block' }}
                    />
                  </div>
                )}

                <div style={{ textAlign: 'center' }}>
                  <div style={{ fontSize: '0.88rem', fontWeight: 800, color: 'var(--text-primary)' }}>
                    Scan QR Code on Mobile Browser (HTTPS)
                  </div>
                  <div style={{ fontSize: '0.75rem', color: 'var(--text-secondary)', marginTop: '3px', display: 'flex', alignItems: 'center', justifyContent: 'center', flexWrap: 'wrap', gap: '6px' }}>
                    <Lock size={13} color="var(--emerald)" />
                    <span>Local HTTPS SSL ({pairInfo?.host_ip}) • Zero Tunnels</span>
                  </div>
                </div>
              </div>

              {/* Direct URL copy field */}
              <div>
                <label style={{ fontSize: '0.72rem', fontWeight: 700, color: 'var(--text-secondary)', display: 'block', marginBottom: '6px' }}>
                  MOBILE SCANNER HTTPS URL (LOCAL WI-FI):
                </label>
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    gap: '8px',
                    background: 'var(--bg-subbox)',
                    padding: '8px 12px',
                    borderRadius: '10px',
                    border: '1px solid var(--border-color)',
                    minWidth: 0
                  }}
                >
                  <input
                    type="text"
                    readOnly
                    value={scannerUrl}
                    style={{
                      flex: 1,
                      minWidth: 0,
                      background: 'transparent',
                      border: 'none',
                      color: 'var(--text-primary)',
                      fontSize: '0.84rem',
                      fontWeight: 600,
                      outline: 'none',
                      fontFamily: 'monospace'
                    }}
                  />
                  <button
                    onClick={copyUrl}
                    style={{
                      background: copied ? 'var(--emerald)' : 'var(--card-bg)',
                      border: '1px solid var(--border-color)',
                      color: copied ? '#fff' : 'var(--text-primary)',
                      padding: '6px 12px',
                      borderRadius: '8px',
                      cursor: 'pointer',
                      display: 'flex',
                      alignItems: 'center',
                      gap: '4px',
                      fontSize: '0.75rem',
                      fontWeight: 700,
                      flexShrink: 0
                    }}
                  >
                    {copied ? <Check size={14} /> : <Copy size={14} />}
                    <span>{copied ? 'Copied' : 'Copy'}</span>
                  </button>
                </div>
              </div>

              {/* 1-Time Mobile SSL Trust Card (Unlocks Continuous Chrome/Safari Live Camera) */}
              {pairInfo?.ca_cert_url && (
                <div
                  style={{
                    background: 'rgba(16, 185, 129, 0.08)',
                    border: '1px solid rgba(16, 185, 129, 0.3)',
                    borderRadius: '14px',
                    padding: '12px 14px',
                    display: 'flex',
                    alignItems: 'center',
                    flexWrap: 'wrap',
                    gap: '12px'
                  }}
                >
                  {pairInfo?.ca_qr_code && (
                    <div style={{ padding: '6px', background: '#fff', borderRadius: '10px', flexShrink: 0 }}>
                      <img src={pairInfo.ca_qr_code} alt="CA Cert QR" style={{ width: '74px', height: '74px', display: 'block' }} />
                    </div>
                  )}
                  <div style={{ fontSize: '0.74rem', color: 'var(--text-primary)', lineHeight: '1.45', flex: '1 1 200px', minWidth: 0 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontWeight: 800, color: 'var(--emerald)', marginBottom: '3px' }}>
                      <ShieldCheck size={15} style={{ flexShrink: 0 }} />
                      <span>1-Time SSL Trust for Continuous Mobile Camera</span>
                    </div>
                    <div>
                      If Chrome blocks camera on first HTTPS visit, scan the small QR (or open{' '}
                      <a
                        href={pairInfo.ca_cert_url}
                        target="_blank"
                        rel="noreferrer"
                        style={{ color: '#34d399', fontWeight: 700, textDecoration: 'underline', wordBreak: 'break-word' }}
                      >
                        SmartDanPeti-RootCA.crt
                      </a>
                      ) and install it under <strong>Phone Settings &rarr; Security &rarr; Install CA Certificate</strong>.
                    </div>
                  </div>
                </div>
              )}

              {/* Direct Flask + OpenCV Wi-Fi IP Camera / Webcam Bridge */}
              <div
                style={{
                  background: 'rgba(59, 130, 246, 0.08)',
                  border: '1px solid rgba(59, 130, 246, 0.25)',
                  borderRadius: '14px',
                  padding: '14px',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '10px'
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontWeight: 800, fontSize: '0.84rem', color: '#60a5fa' }}>
                  <Video size={17} style={{ flexShrink: 0 }} />
                  <span>Direct OpenCV Conveyor Stream (Wi-Fi IP Camera / USB Cam)</span>
                </div>
                <div style={{ fontSize: '0.74rem', color: 'var(--text-secondary)', lineHeight: '1.4' }}>
                  Run <strong>IP Webcam</strong> app on your phone (or enter <code>0</code> for PC webcam) to stream directly into Flask + OpenCV over Wi-Fi — continuous 30fps conveyor counting with <strong>zero browser permission issues</strong>.
                </div>

                <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
                  <input
                    type="text"
                    value={streamSource}
                    onChange={(e) => setStreamSource(e.target.value)}
                    placeholder="http://192.168.1.x:8080/video or 0"
                    style={{
                      flex: '1 1 180px',
                      minWidth: 0,
                      background: 'var(--bg-subbox)',
                      border: '1px solid var(--border-color)',
                      color: 'var(--text-primary)',
                      padding: '8px 10px',
                      borderRadius: '8px',
                      fontSize: '0.8rem',
                      fontFamily: 'monospace'
                    }}
                  />
                  <button
                    onClick={handleToggleOpenCVStream}
                    style={{
                      background: streamRunning ? '#ef4444' : '#3b82f6',
                      color: '#fff',
                      border: 'none',
                      padding: '8px 14px',
                      borderRadius: '8px',
                      fontWeight: 800,
                      fontSize: '0.78rem',
                      cursor: 'pointer'
                    }}
                  >
                    {streamRunning ? 'Stop Stream' : 'Start OpenCV'}
                  </button>
                </div>

                {streamErr && (
                  <div style={{ fontSize: '0.74rem', color: '#f87171' }}>{streamErr}</div>
                )}

                {streamRunning && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
                    <img
                      src={`/cv/video_feed?t=${Date.now()}`}
                      alt="Live OpenCV Conveyor Feed"
                      style={{ width: '100%', borderRadius: '10px', border: '1px solid rgba(59, 130, 246, 0.4)' }}
                    />
                    <div style={{ fontSize: '0.72rem', color: 'var(--emerald)', fontWeight: 700, display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                      <span>{streamStatusText}</span>
                      <button
                        onClick={() => api.calibrateOpenCVBelt({ device_id: 'opencv_live_stream' })}
                        style={{
                          background: 'rgba(16, 185, 129, 0.2)',
                          border: '1px solid rgba(16, 185, 129, 0.4)',
                          color: '#10b981',
                          padding: '4px 8px',
                          borderRadius: '6px',
                          fontSize: '0.7rem',
                          fontWeight: 700,
                          cursor: 'pointer'
                        }}
                      >
                        Calibrate Belt
                      </button>
                    </div>
                  </div>
                )}
              </div>

              {/* Conveyor Tip */}
              <div
                style={{
                  background: 'rgba(245, 158, 11, 0.08)',
                  border: '1px solid rgba(245, 158, 11, 0.25)',
                  borderRadius: '12px',
                  padding: '10px 14px',
                  fontSize: '0.76rem',
                  color: 'var(--text-primary)',
                  display: 'flex',
                  gap: '10px',
                  alignItems: 'flex-start'
                }}
              >
                <Sparkles size={17} color="var(--gold-primary)" style={{ flexShrink: 0, marginTop: '2px' }} />
                <div>
                  <strong style={{ color: 'var(--gold-primary)' }}>Conveyor Single-Scan Guarantee:</strong> OpenCV tracks contours across the scan gate and counts each passing banknote <strong>strictly ONCE</strong>, locking until the note exits the belt view.
                </div>
              </div>

              {/* Launch directly on this computer */}
              <button
                onClick={() => {
                  onClose();
                  if (onLaunchLocalScanner) onLaunchLocalScanner();
                }}
                style={{
                  background: 'var(--gold-primary)',
                  border: 'none',
                  color: 'var(--gold-btn-text)',
                  padding: '12px',
                  borderRadius: '12px',
                  cursor: 'pointer',
                  fontWeight: 800,
                  fontSize: '0.9rem',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: '8px',
                  boxShadow: '0 4px 14px rgba(245, 158, 11, 0.3)'
                }}
              >
                <Camera size={18} />
                <span>Open Conveyor Scanner View on This PC</span>
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
