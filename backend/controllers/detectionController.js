const os = require('os');
const fs = require('fs');
const path = require('path');
const QRCode = require('qrcode');
const { pool } = require('../config/db');

const VALID_DENOMINATIONS = [10, 20, 50, 100, 200, 500];
const DENOM_ID_MAP = {
  500: 'n500',
  200: 'n200',
  100: 'n100',
  50: 'n50',
  20: 'n20',
  10: 'n10'
};
const DENOM_COLOR_MAP = {
  500: '#3b82f6',
  200: '#f59e0b',
  100: '#a855f7',
  50: '#10b981',
  20: '#ec4899',
  10: '#06b6d4'
};

// In-memory sliding window for debounce & replay guard
const recentScanCache = new Map();
const DEBOUNCE_WINDOW_MS = 450; // Short hardware-level floor; conveyor exit gate assigns unique scan_token per physical note

// Live SSE subscribers (CountingDashboard receives instant <50ms updates on mobile scan)
const sseClients = new Set();

function broadcastDetectionEvent(payload) {
  const frame = `data: ${JSON.stringify(payload)}\n\n`;
  for (const res of sseClients) {
    try {
      res.write(frame);
    } catch (e) {
      sseClients.delete(res);
    }
  }
}

function streamDetectionEvents(req, res) {
  res.writeHead(200, {
    'Content-Type': 'text/event-stream',
    'Cache-Control': 'no-cache, no-transform',
    Connection: 'keep-alive'
  });
  res.write('event: ping\ndata: ok\n\n');
  sseClients.add(res);
  req.on('close', () => {
    sseClients.delete(res);
  });
}

// Lightweight TTL cache for static lookup tables to avoid remote MySQL round trips per note
const lookupCache = {
  threshold: 0.85,
  thresholdExpires: 0,
  boxIds: new Set(),
  boxExpires: 0,
  causeIds: new Set(),
  causeExpires: 0
};

async function getPendingDetections(req, res) {
  try {
    const status = req.query.status || 'PENDING';
    const [rows] = await pool.query(
      `SELECT d.*, b.name as box_name, b.box_uid, b.location as box_location,
              c.name as cause_name, c.code as cause_code,
              u.name as reviewed_by_name
       FROM pending_detections d
       LEFT JOIN smart_boxes b ON d.box_id = b.id
       LEFT JOIN causes c ON d.cause_id = c.id
       LEFT JOIN users u ON d.reviewed_by_user_id = u.id
       WHERE d.status = ?
       ORDER BY d.created_at DESC`,
      [status]
    );

    const [stats] = await pool.query(
      `SELECT 
         COUNT(*) as total_pending,
         COALESCE(SUM(detected_denomination), 0) as pending_value,
         COALESCE(AVG(confidence_score) * 100, 0) as avg_confidence
       FROM pending_detections 
       WHERE status = 'PENDING'`
    );

    return res.json({
      success: true,
      detections: rows,
      stats: {
        total_pending: stats[0].total_pending,
        pending_value: parseFloat(stats[0].pending_value),
        avg_confidence: Math.round(stats[0].avg_confidence)
      }
    });
  } catch (error) {
    if (error.code === 'ECONNREFUSED' || error.message?.includes('ECONNREFUSED')) { return res.json({ success: true, detections: [], stats: { total_pending: 0, pending_value: 0, avg_confidence: 95 }, isDemo: true }); }
    console.error('Error fetching pending detections:', error);
    return res.status(500).json({ success: false, message: 'Failed to retrieve pending detections.' });
  }
}

async function simulateDetection(req, res) {
  try {
    const { box_id, detected_denomination, confidence_score, sensor_type, notes, cause_id } = req.body;
    
    const denom = parseInt(detected_denomination || '500', 10);
    const boxId = parseInt(box_id || '1', 10);
    const causeId = parseInt(cause_id || '1', 10);
    const confidence = parseFloat(confidence_score || '0.92');
    const sensor = sensor_type || 'OPTICAL_SPECTRAL';
    const randomSerial = `${Math.floor(1 + Math.random() * 9)}${String.fromCharCode(65 + Math.floor(Math.random() * 26))}${String.fromCharCode(65 + Math.floor(Math.random() * 26))} ${Math.floor(100000 + Math.random() * 900000)}`;

    const [result] = await pool.query(
      `INSERT INTO pending_detections (
        box_id, detected_denomination, confidence_score, sensor_type,
        mode, serial_number_snippet, status, cause_id, notes
      ) VALUES (?, ?, ?, ?, 'DEMO_SIMULATION', ?, 'PENDING', ?, ?)`,
      [
        boxId,
        denom,
        confidence,
        sensor,
        randomSerial,
        causeId,
        notes || `Simulated ${denom} INR bill insertion. Optical spectral & UV watermark scan logged.`
      ]
    );

    return res.status(201).json({
      success: true,
      message: `Demo detection logged: ₹${denom} banknote captured in verification buffer.`,
      detection_id: result.insertId,
      denomination: denom,
      confidence_score: confidence,
      serial_snippet: randomSerial
    });
  } catch (error) {
    console.error('Error simulating detection:', error);
    return res.status(500).json({ success: false, message: 'Failed to simulate banknote detection.' });
  }
}

async function approveDetection(req, res) {
  const connection = await pool.getConnection();
  try {
    await connection.beginTransaction();

    const { id } = req.params;
    const { override_denomination, notes } = req.body;
    const reviewerId = req.user ? req.user.id : 1;
    const reviewerName = req.user ? req.user.name : 'System Auditor';

    const [rows] = await connection.query('SELECT * FROM pending_detections WHERE id = ?', [id]);
    if (rows.length === 0) {
      await connection.rollback();
      return res.status(404).json({ success: false, message: 'Detection record not found.' });
    }

    const detection = rows[0];
    if (detection.status !== 'PENDING') {
      await connection.rollback();
      return res.status(400).json({ success: false, message: `Detection already marked as ${detection.status}.` });
    }

    const finalAmount = parseFloat(override_denomination || detection.detected_denomination);
    const receiptNumber = `SDP-DET-${Date.now().toString().slice(-6)}-${Math.floor(100 + Math.random() * 900)}`;
    const transactionId = `HW-DET-${Date.now().toString().slice(-8)}`;

    // 1. Insert official donation record
    await connection.query(
      `INSERT INTO donations (
        receipt_number, transaction_id, box_id, cause_id, donor_name,
        amount, payment_method, payment_status, is_anonymous
      ) VALUES (?, ?, ?, ?, 'Devotee (Verified Hardware Deposit)', ?, 'CASH_BOX', 'COMPLETED', 1)`,
      [receiptNumber, transactionId, detection.box_id, detection.cause_id, finalAmount]
    );

    // 2. Increment cause collected amount
    await connection.query(
      'UPDATE causes SET collected_amount = collected_amount + ? WHERE id = ?',
      [finalAmount, detection.cause_id]
    );

    // 3. Update smart box cash & weight
    const [boxRows] = await connection.query('SELECT * FROM smart_boxes WHERE id = ?', [detection.box_id]);
    if (boxRows.length > 0) {
      const box = boxRows[0];
      const newCash = parseFloat(box.current_cash_amount) + finalAmount;
      const addedWeight = (finalAmount / 500) * 0.05 + 0.02;
      const newWeight = Math.min(parseFloat(box.max_weight_kg), parseFloat(box.weight_kg) + addedWeight);
      const newFill = Math.min(100, Math.round((newWeight / parseFloat(box.max_weight_kg)) * 100));

      await connection.query(
        `UPDATE smart_boxes 
         SET current_cash_amount = ?, weight_kg = ?, fill_percentage = ?, last_heartbeat = NOW()
         WHERE id = ?`,
        [newCash, newWeight.toFixed(2), newFill, detection.box_id]
      );
    }

    // 3b. Update cash_denominations
    const denomId = DENOM_ID_MAP[finalAmount] || 'n500';
    const denomColor = DENOM_COLOR_MAP[finalAmount] || '#3b82f6';
    await connection.query(
      `INSERT INTO cash_denominations (id, name, value, type, color, daily, weekly, monthly, yearly)
       VALUES (?, ?, ?, 'note', ?, 1, 1, 1, 1)
       ON DUPLICATE KEY UPDATE 
         daily = daily + 1,
         weekly = weekly + 1,
         monthly = monthly + 1,
         yearly = yearly + 1`,
      [denomId, `₹${finalAmount} Note`, finalAmount, denomColor]
    );

    // 4. Mark detection as APPROVED
    await connection.query(
      `UPDATE pending_detections 
       SET status = 'APPROVED', reviewed_by_user_id = ?, reviewed_at = NOW(), notes = COALESCE(?, notes)
       WHERE id = ?`,
      [reviewerId, notes || `Verified & confirmed by ${reviewerName}`, id]
    );

    // 5. Audit log
    await connection.query(
      `INSERT INTO audit_logs (user_id, user_name, action, entity_type, entity_id, details)
       VALUES (?, ?, 'DETECTION_APPROVED', 'PENDING_DETECTION', ?, ?)`,
      [
        reviewerId,
        reviewerName,
        id.toString(),
        `Approved ₹${finalAmount} banknote detection from Box #${detection.box_id}. Receipt #${receiptNumber} generated.`
      ]
    );

    await connection.commit();

    return res.json({
      success: true,
      message: `Banknote of ₹${finalAmount} verified and posted to official trust ledger.`,
      receipt_number: receiptNumber
    });
  } catch (error) {
    await connection.rollback();
    console.error('Error approving detection:', error);
    return res.status(500).json({ success: false, message: 'Failed to approve detection.' });
  } finally {
    connection.release();
  }
}

async function rejectDetection(req, res) {
  try {
    const { id } = req.params;
    const { reason } = req.body;
    const reviewerId = req.user ? req.user.id : 1;
    const reviewerName = req.user ? req.user.name : 'System Auditor';

    const [rows] = await pool.query('SELECT * FROM pending_detections WHERE id = ?', [id]);
    if (rows.length === 0) {
      return res.status(404).json({ success: false, message: 'Detection record not found.' });
    }

    await pool.query(
      `UPDATE pending_detections 
       SET status = 'REJECTED', reviewed_by_user_id = ?, reviewed_at = NOW(), notes = ?
       WHERE id = ?`,
      [reviewerId, reason || 'Rejected: Counterfeit/mutilated/foreign token', id]
    );

    await pool.query(
      `INSERT INTO audit_logs (user_id, user_name, action, entity_type, entity_id, details)
       VALUES (?, ?, 'DETECTION_REJECTED', 'PENDING_DETECTION', ?, ?)`,
      [reviewerId, reviewerName, id.toString(), `Rejected detection #${id}: ${reason || 'Unacceptable banknote'}`]
    );

    return res.json({ success: true, message: 'Detection rejected and flagged in rejection log.' });
  } catch (error) {
    console.error('Error rejecting detection:', error);
    return res.status(500).json({ success: false, message: 'Failed to reject detection.' });
  }
}

async function handleCameraScan(req, res) {
  let connection = null;
  try {
    const {
      denomination,
      confidence = 0.90,
      box_id = 1,
      cause_id = 1,
      device_id = 'MOBILE_CAMERA_01',
      device_label = 'Smartphone Camera Scanner',
      scan_token,
      notes,
      serial_snippet,
      currency_type
    } = req.body;

    const denom = parseInt(denomination, 10);
    if (!VALID_DENOMINATIONS.includes(denom)) {
      return res.status(400).json({
        success: false,
        message: `Invalid banknote denomination ₹${denomination}. Allowed values are ₹10, ₹20, ₹50, ₹100, ₹200, ₹500.`
      });
    }

    const denomType = 'note';
    const conf = Math.max(0, Math.min(1, parseFloat(confidence) || 0.90));
    const boxId = parseInt(box_id, 10) || 1;
    const causeId = parseInt(cause_id, 10) || 1;
    const denomId = DENOM_ID_MAP[denom];
    const denomLabel = `₹${denom} Note`;
    const denomColor = DENOM_COLOR_MAP[denom] || '#3b82f6';

    // 1. Debounce and Duplicate check
    const now = Date.now();
    const cacheKey = `${device_id}_${denom}`;
    const tokenKey = scan_token ? `token_${scan_token}` : null;

    if (tokenKey && recentScanCache.has(tokenKey)) {
      return res.status(200).json({
        success: true,
        duplicate: true,
        message: 'Duplicate scan token detected; event safely ignored.',
        denomination: denom
      });
    }

    if (recentScanCache.has(cacheKey)) {
      const lastTime = recentScanCache.get(cacheKey);
      if (now - lastTime < DEBOUNCE_WINDOW_MS) {
        return res.status(200).json({
          success: true,
          duplicate: true,
          message: `Rapid duplicate scan debounced (${Math.round((DEBOUNCE_WINDOW_MS - (now - lastTime)) / 1000)}s cool-off remaining).`,
          denomination: denom
        });
      }
    }

    // Set cache keys
    recentScanCache.set(cacheKey, now);
    if (tokenKey) recentScanCache.set(tokenKey, now);

    // Garbage collect cache older than 15 seconds
    if (recentScanCache.size > 200) {
      for (const [k, time] of recentScanCache.entries()) {
        if (now - time > 15000) recentScanCache.delete(k);
      }
    }

    // Broadcast instantly to live dashboard UI before remote DB round trips finish
    if (conf >= (lookupCache.threshold || 0.85)) {
      broadcastDetectionEvent({
        type: 'note_credited',
        denomination: denom,
        denomId,
        amount: denom,
        confidence: conf,
        scan_token: scan_token || `${now}_${denom}`
      });
    }

    // 2. Fetch system settings for auto-approve threshold (with 30s TTL cache)
    let autoApproveThreshold = lookupCache.threshold;
    if (Date.now() > lookupCache.thresholdExpires) {
      try {
        const [settingsRows] = await pool.query('SELECT auto_approve_threshold FROM app_settings WHERE id = 1');
        if (settingsRows.length > 0 && settingsRows[0].auto_approve_threshold) {
          autoApproveThreshold = parseFloat(settingsRows[0].auto_approve_threshold);
          lookupCache.threshold = autoApproveThreshold;
        }
        lookupCache.thresholdExpires = Date.now() + 30000;
      } catch (e) {
        // fallback to cached/default 0.85
      }
    }

    const isAutoApproved = conf >= autoApproveThreshold;
    const serialNumber = serial_snippet || `${Math.floor(1 + Math.random() * 9)}${String.fromCharCode(65 + Math.floor(Math.random() * 26))}${String.fromCharCode(65 + Math.floor(Math.random() * 26))} ${Math.floor(100000 + Math.random() * 900000)}`;
    const receiptNumber = `SDP-CAM-${Date.now().toString().slice(-6)}-${Math.floor(100 + Math.random() * 900)}`;
    const transactionId = `CAM-DET-${Date.now().toString().slice(-8)}`;

    connection = await pool.getConnection();
    await connection.beginTransaction();

    // Verify or auto-resolve box_id & cause_id (cached for 60s to skip remote round trips)
    let actualBoxId = lookupCache.boxIds.has(boxId) && Date.now() < lookupCache.boxExpires ? boxId : null;
    if (!actualBoxId) {
      const [boxCheck] = await connection.query('SELECT id FROM smart_boxes WHERE id = ?', [boxId]);
      if (boxCheck.length > 0) {
        actualBoxId = boxCheck[0].id;
      } else {
        const [anyBox] = await connection.query('SELECT id FROM smart_boxes LIMIT 1');
        if (anyBox.length > 0) {
          actualBoxId = anyBox[0].id;
        } else {
          const [newBox] = await connection.query(
            `INSERT INTO smart_boxes (id, box_uid, name, location, status, ip_address, battery_pct, current_cash_amount, fill_percentage, weight_kg, max_weight_kg)
             VALUES (1, 'SDP-SANCTUM-01', 'Sanctum Sanctorum Dan Peti', 'Main Temple Sanctum', 'ONLINE', '192.168.1.101', 98, 0.00, 0, 0.00, 25.00)`
          );
          actualBoxId = newBox.insertId || 1;
        }
      }
      lookupCache.boxIds.add(actualBoxId);
      lookupCache.boxExpires = Date.now() + 60000;
    }

    let actualCauseId = lookupCache.causeIds.has(causeId) && Date.now() < lookupCache.causeExpires ? causeId : null;
    if (!actualCauseId) {
      const [causeCheck] = await connection.query('SELECT id FROM causes WHERE id = ?', [causeId]);
      if (causeCheck.length > 0) {
        actualCauseId = causeCheck[0].id;
      } else {
        const [anyCause] = await connection.query('SELECT id FROM causes LIMIT 1');
        if (anyCause.length > 0) {
          actualCauseId = anyCause[0].id;
        } else {
          const [newCause] = await connection.query(
            `INSERT INTO causes (id, name, code, tagline, description, target_amount, collected_amount, icon)
             VALUES (1, 'Annadanam - Free Meals for Devotees', 'ANNADANAM', 'Daily community kitchen', 'Nutritious meals for devotees', 1000000.00, 0.00, 'Utensils')`
          );
          actualCauseId = newCause.insertId || 1;
        }
      }
      lookupCache.causeIds.add(actualCauseId);
      lookupCache.causeExpires = Date.now() + 60000;
    }

    if (isAutoApproved) {
      // A. High-confidence detection: Parallelized instant auto-credit to ledger & box
      const [, , , , [detResult]] = await Promise.all([
        connection.query(
          `INSERT INTO donations (
            receipt_number, transaction_id, box_id, cause_id, donor_name,
            amount, payment_method, payment_status, is_anonymous
          ) VALUES (?, ?, ?, ?, 'Devotee (Mobile Optical Scan)', ?, 'CASH_BOX', 'COMPLETED', 1)`,
          [receiptNumber, transactionId, actualBoxId, actualCauseId, denom]
        ),
        connection.query(
          `INSERT INTO cash_denominations (id, name, value, type, color, daily, weekly, monthly, yearly)
           VALUES (?, ?, ?, ?, ?, 1, 1, 1, 1)
           ON DUPLICATE KEY UPDATE 
             daily = daily + 1,
             weekly = weekly + 1,
             monthly = monthly + 1,
             yearly = yearly + 1`,
          [denomId, denomLabel, denom, denomType, denomColor]
        ),
        connection.query(
          `UPDATE smart_boxes 
           SET current_cash_amount = current_cash_amount + ?,
               weight_kg = ROUND(LEAST(max_weight_kg, weight_kg + 0.0012), 2),
               fill_percentage = LEAST(100, ROUND((LEAST(max_weight_kg, weight_kg + 0.0012) / GREATEST(0.01, max_weight_kg)) * 100)),
               last_heartbeat = NOW()
           WHERE id = ?`,
          [denom, actualBoxId]
        ),
        connection.query(
          'UPDATE causes SET collected_amount = collected_amount + ? WHERE id = ?',
          [denom, actualCauseId]
        ),
        connection.query(
          `INSERT INTO pending_detections (
            box_id, detected_denomination, confidence_score, sensor_type,
            mode, serial_number_snippet, status, cause_id, notes, reviewed_at
          ) VALUES (?, ?, ?, 'MOBILE_CAMERA_AI', 'LIVE_HARDWARE', ?, 'APPROVED', ?, ?, NOW())`,
          [
            actualBoxId,
            denom,
            conf,
            serialNumber,
            actualCauseId,
            notes || `Auto-approved: Optical scan matched ₹${denom} banknote (${Math.round(conf * 100)}% match). Captured via ${device_label}.`
          ]
        ),
        connection.query(
          `INSERT INTO audit_logs (user_name, action, entity_type, entity_id, details)
           VALUES (?, 'CAMERA_NOTE_RECORDED', 'DONATION', ?, ?)`,
          [
            device_label,
            receiptNumber,
            `Mobile camera detected and credited ₹${denom} note into Box #${actualBoxId} (Confidence: ${Math.round(conf * 100)}%).`
          ]
        )
      ]);

      await connection.commit();

      return res.status(201).json({
        success: true,
        status: 'APPROVED',
        auto_approved: true,
        denomination: denom,
        amount: denom,
        confidence: conf,
        receipt_number: receiptNumber,
        transaction_id: transactionId,
        detection_id: detResult.insertId,
        message: `₹${denom} banknote verified and credited to Dan Peti cash count!`
      });

    } else {
      // B. Moderate / Borderline confidence: Send to Pending Review buffer
      const [detResult] = await connection.query(
        `INSERT INTO pending_detections (
          box_id, detected_denomination, confidence_score, sensor_type,
          mode, serial_number_snippet, status, cause_id, notes
        ) VALUES (?, ?, ?, 'MOBILE_CAMERA_AI', 'LIVE_HARDWARE', ?, 'PENDING', ?, ?)`,
        [
          actualBoxId,
          denom,
          conf,
          serialNumber,
          actualCauseId,
          notes || `Flagged for human review: Camera optical match ₹${denom} with ${Math.round(conf * 100)}% confidence (below ${Math.round(autoApproveThreshold * 100)}% auto-approval threshold).`
        ]
      );

      await connection.commit();

      return res.status(202).json({
        success: true,
        status: 'PENDING',
        auto_approved: false,
        denomination: denom,
        confidence: conf,
        detection_id: detResult.insertId,
        message: `₹${denom} banknote captured (${Math.round(conf * 100)}% confidence). Sent to Pending Review for human confirmation.`
      });
    }

  } catch (error) {
    if (connection) await connection.rollback();
    console.error('Error in handleCameraScan:', error);
    return res.status(500).json({ success: false, message: 'Failed to process camera scan: ' + error.message });
  } finally {
    if (connection) connection.release();
  }
}

function getActiveLocalIp() {
  const interfaces = os.networkInterfaces();
  const candidates = [];

  for (const name of Object.keys(interfaces)) {
    const lowerName = name.toLowerCase();
    if (
      lowerName.includes('vmware') ||
      lowerName.includes('virtual') ||
      lowerName.includes('vbox') ||
      lowerName.includes('wsl') ||
      lowerName.includes('bluetooth') ||
      lowerName.includes('loopback')
    ) {
      continue;
    }

    for (const iface of interfaces[name]) {
      if (iface.family === 'IPv4' && !iface.internal) {
        const ip = iface.address;
        if (ip.startsWith('169.254.')) continue;

        let priority = 1;
        if (lowerName.includes('wi-fi') || lowerName.includes('wlan') || lowerName.includes('wireless')) {
          priority = 10;
        } else if (lowerName.includes('ethernet') || lowerName.includes('eth')) {
          priority = 8;
        } else if (ip.startsWith('192.168.') || ip.startsWith('10.')) {
          priority = 5;
        }

        candidates.push({ ip, priority });
      }
    }
  }

  candidates.sort((a, b) => b.priority - a.priority);
  if (candidates.length > 0) {
    return candidates[0].ip;
  }

  for (const name of Object.keys(interfaces)) {
    for (const iface of interfaces[name]) {
      if (iface.family === 'IPv4' && !iface.internal && !iface.address.startsWith('169.254.')) {
        return iface.address;
      }
    }
  }

  return '127.0.0.1';
}

async function getScannerPairInfo(req, res) {
  try {
    const hostIp = getActiveLocalIp();
    const frontendPort = 5174;
    const scannerUrlHttps = `https://${hostIp}:${frontendPort}/scanner`;
    const caCertUrl = `http://${hostIp}:5005/cv/ca-cert`;

    // Extract client IP cleanly (helpful to pre-fill Mobile Wi-Fi IP Camera stream URL)
    const rawRemote = req.headers['x-forwarded-for'] || req.socket?.remoteAddress || '';
    const clientIp = String(rawRemote).split(',')[0].trim().replace(/^::ffff:/, '');

    const qrDataUrl = await QRCode.toDataURL(scannerUrlHttps, {
      margin: 2,
      width: 280,
      color: { dark: '#1e293b', light: '#ffffff' }
    });

    const caQrDataUrl = await QRCode.toDataURL(caCertUrl, {
      margin: 2,
      width: 180,
      color: { dark: '#0f172a', light: '#ffffff' }
    });

    let boxes = lookupCache.boxesList || [{ id: 1, box_uid: 'SDP-SANCTUM-01', name: 'Sanctum Sanctorum Dan Peti', location: 'Main Temple' }];
    let causes = lookupCache.causesList || [{ id: 1, name: 'Annadanam - Free Meals for Devotees', code: 'ANNADANAM' }];

    if (!lookupCache.pairMetaExpires || Date.now() > lookupCache.pairMetaExpires) {
      try {
        const dbRace = Promise.all([
          pool.query('SELECT id, box_uid, name, location, status FROM smart_boxes ORDER BY id ASC'),
          pool.query('SELECT id, name, code FROM causes WHERE is_active = 1 ORDER BY id ASC')
        ]);
        const timeoutRace = new Promise((_, reject) => setTimeout(() => reject(new Error('DB timeout')), 2000));
        const [[boxRows], [causeRows]] = await Promise.race([dbRace, timeoutRace]);
        if (Array.isArray(boxRows) && boxRows.length > 0) {
          boxes = boxRows;
          lookupCache.boxesList = boxRows;
        }
        if (Array.isArray(causeRows) && causeRows.length > 0) {
          causes = causeRows;
          lookupCache.causesList = causeRows;
        }
        lookupCache.pairMetaExpires = Date.now() + 60000;
      } catch (e) {
        // Use cached/default boxes & causes immediately if remote DB is slow/offline
      }
    }

    return res.json({
      success: true,
      host_ip: hostIp,
      client_ip: (clientIp && clientIp !== '127.0.0.1' && clientIp !== '::1') ? clientIp : '',
      scanner_url: scannerUrlHttps,
      local_scanner_url: scannerUrlHttps,
      ca_cert_url: caCertUrl,
      ca_qr_code: caQrDataUrl,
      cv_api_url: `http://${hostIp}:5005/cv`,
      qr_code: qrDataUrl,
      local_qr_code: qrDataUrl,
      boxes,
      causes,
      default_box_id: boxes[0]?.id || 1,
      default_cause_id: causes[0]?.id || 1,
      auto_approve_threshold: 0.85,
      supported_denominations: [500, 200, 100, 50, 20, 10, 5, 2, 1]
    });
  } catch (error) {
    console.error('Error generating scanner pair info:', error);
    return res.status(500).json({ success: false, message: error.message });
  }
}

module.exports = {
  getPendingDetections,
  simulateDetection,
  approveDetection,
  rejectDetection,
  handleCameraScan,
  getScannerPairInfo,
  streamDetectionEvents
};
