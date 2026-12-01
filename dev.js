const { spawn, execFileSync } = require('child_process');
const path = require('path');
const readline = require('readline');
const net = require('net');
const fs = require('fs');
const os = require('os');

const envPath = path.join(__dirname, 'backend', '.env');
if (fs.existsSync(envPath)) {
  try {
    const dotenvPath = path.join(__dirname, 'backend', 'node_modules', 'dotenv');
    require(fs.existsSync(dotenvPath) ? dotenvPath : 'dotenv').config({ path: envPath });
  } catch (e) {
    const lines = fs.readFileSync(envPath, 'utf8').split(/\r?\n/);
    for (const line of lines) {
      const trimmed = line.trim();
      if (!trimmed || trimmed.startsWith('#')) continue;
      const eqIdx = trimmed.indexOf('=');
      if (eqIdx > 0) {
        const key = trimmed.slice(0, eqIdx).trim();
        const val = trimmed.slice(eqIdx + 1).trim().replace(/^['"]|['"]$/g, '');
        if (!(key in process.env)) process.env[key] = val;
      }
    }
  }
}

const dbHost = process.env.DB_HOST || 'sql.freedb.tech';
const dbPort = process.env.DB_PORT || '3306';
const dbName = process.env.DB_NAME || 'freedb_T8zrBxcy';

// Ensure any old tunnel file is removed (runs purely on Local Wi-Fi)
try {
  const staleTunnel = path.join(__dirname, 'backend', 'tunnel_url.txt');
  if (fs.existsSync(staleTunnel)) fs.unlinkSync(staleTunnel);
} catch (e) {}

function getActiveLocalIp() {
  const interfaces = os.networkInterfaces();
  const candidates = [];
  for (const name of Object.keys(interfaces)) {
    const lowerName = name.toLowerCase();
    if (lowerName.includes('vmware') || lowerName.includes('virtual') || lowerName.includes('vbox') || lowerName.includes('wsl') || lowerName.includes('bluetooth') || lowerName.includes('loopback')) {
      continue;
    }
    for (const iface of interfaces[name]) {
      if (iface.family === 'IPv4' && !iface.internal) {
        const ip = iface.address;
        if (ip.startsWith('169.254.')) continue;
        let priority = 1;
        if (lowerName.includes('wi-fi') || lowerName.includes('wlan') || lowerName.includes('wireless')) priority = 10;
        else if (lowerName.includes('ethernet') || lowerName.includes('eth')) priority = 8;
        else if (ip.startsWith('192.168.') || ip.startsWith('10.')) priority = 5;
        candidates.push({ ip, priority });
      }
    }
  }
  candidates.sort((a, b) => b.priority - a.priority);
  return candidates[0]?.ip || '127.0.0.1';
}

const localIp = getActiveLocalIp();

const isWin = process.platform === 'win32';
const npmCmd = isWin ? 'npm.cmd' : 'npm';

/**
 * Resolve a working Python executable (skipping Windows Store AppExecutionAlias stubs)
 * and preferring interpreters that already have Flask + OpenCV installed.
 */
function resolvePythonExecutable() {
  const candidates = [];
  if (process.env.PYTHON) candidates.push(process.env.PYTHON);

  const venvRelPaths = isWin
    ? [
        path.join('cv_backend', '.venv', 'Scripts', 'python.exe'),
        path.join('.venv', 'Scripts', 'python.exe')
      ]
    : [
        path.join('cv_backend', '.venv', 'bin', 'python'),
        path.join('.venv', 'bin', 'python')
      ];
  for (const rel of venvRelPaths) {
    const full = path.join(__dirname, rel);
    if (fs.existsSync(full)) candidates.push(full);
  }

  if (isWin) {
    const localPython = path.join(os.homedir(), 'AppData', 'Local', 'Python', 'bin', 'python.exe');
    if (fs.existsSync(localPython)) candidates.push(localPython);
    try {
      const pyResolved = execFileSync('py', ['-3', '-c', 'import sys; print(sys.executable)'], {
        encoding: 'utf8',
        stdio: ['ignore', 'pipe', 'ignore']
      }).trim();
      if (pyResolved) candidates.push(pyResolved);
    } catch (e) {}
  }

  candidates.push('python3', 'python');

  const probe = (args) => {
    for (const cmd of candidates) {
      try {
        execFileSync(cmd, args, { stdio: 'ignore' });
        return cmd;
      } catch (e) {}
    }
    return null;
  };

  return probe(['-c', 'import flask, cv2, cryptography']) || probe(['-c', 'import sys']) || 'python';
}

const pythonCmd = resolvePythonExecutable();

// Ensure local Root CA + IP-SAN SSL certificate matches current active Wi-Fi IP
try {
  execFileSync(pythonCmd, [path.join(__dirname, 'cv_backend', 'generate_certs.py')], { stdio: 'inherit' });
} catch (e) {
  console.warn('[SSL Notice] Could not run certificate generator:', e.message);
}

console.log('\x1b[33m====================================================\x1b[0m');
console.log('\x1b[1m\x1b[36m  🚀 Smart Dan Peti HTTPS + Flask/OpenCV\x1b[0m');
console.log('  • Localhost Web App : \x1b[32mhttps://localhost:5174\x1b[0m');
console.log(`  • Local Wi-Fi App   : \x1b[32mhttps://${localIp}:5174\x1b[0m`);
console.log(`  • Mobile Scanner LAN: \x1b[1m\x1b[33mhttps://${localIp}:5174/scanner\x1b[0m`);
console.log(`  • Mobile CA Cert URL: \x1b[36mhttp://${localIp}:5005/cv/ca-cert\x1b[0m`);
console.log(`  • Node Backend API  : \x1b[32mhttp://${localIp}:5000/api\x1b[0m`);
console.log(`  • Flask + OpenCV CV : \x1b[32mhttp://${localIp}:5005/cv/health\x1b[0m`);
console.log(`  • Database          : \x1b[32mMySQL (${dbHost}:${dbPort} / ${dbName})\x1b[0m`);
console.log('\x1b[33m====================================================\x1b[0m\n');

// Auto-check and start MySQL if using local XAMPP
function ensureMysql(callback) {
  if (dbHost !== 'localhost' && dbHost !== '127.0.0.1') {
    console.log(`\x1b[32m[Database] Configured for remote MySQL host: ${dbHost}:${dbPort}\x1b[0m`);
    return callback();
  }
  function checkPort(cb) {
    const socket = new net.Socket();
    socket.setTimeout(600);
    socket.on('connect', () => {
      socket.destroy();
      cb(true);
    });
    socket.on('error', () => {
      socket.destroy();
      cb(false);
    });
    socket.on('timeout', () => {
      socket.destroy();
      cb(false);
    });
    socket.connect(3306, '127.0.0.1');
  }

  checkPort((isOpen) => {
    if (isOpen) {
      console.log('\x1b[32m[Database] MySQL service detected and running on port 3306.\x1b[0m');
      return callback();
    }

    const xamppMysqld = 'C:\\xampp\\mysql\\bin\\mysqld.exe';
    const xamppIni = 'C:\\xampp\\mysql\\bin\\my.ini';
    if (fs.existsSync(xamppMysqld) && fs.existsSync(xamppIni)) {
      console.log('\x1b[33m[Database] Auto-starting MySQL service from XAMPP...\x1b[0m');
      try {
        const proc = spawn(xamppMysqld, [`--defaults-file=${xamppIni}`, '--standalone'], {
          detached: true,
          stdio: 'ignore'
        });
        proc.unref();
      } catch (e) {}

      let attempts = 0;
      const interval = setInterval(() => {
        attempts++;
        checkPort((ready) => {
          if (ready) {
            clearInterval(interval);
            console.log('\x1b[32m[Database] MySQL service started successfully and connected.\x1b[0m');
            callback();
          } else if (attempts > 10) {
            clearInterval(interval);
            console.log('\x1b[33m[Database Notice] Proceeding to start servers...\x1b[0m');
            callback();
          }
        });
      }, 500);
    } else {
      console.log('\x1b[33m[Database Notice] MySQL port check finished.\x1b[0m');
      callback();
    }
  });
}

function startProcess(name, colorPrefix, cmd, args, cwd, useShell = true) {
  const child = spawn(cmd, args, {
    cwd,
    shell: useShell ? isWin : false,
    stdio: ['ignore', 'pipe', 'pipe'],
    env: { ...process.env, FORCE_COLOR: '1', PYTHONUNBUFFERED: '1' }
  });

  if (child.stdout) {
    const rlOut = readline.createInterface({ input: child.stdout });
    rlOut.on('line', (line) => {
      console.log(`${colorPrefix} ${line}`);
    });
  }

  if (child.stderr) {
    const rlErr = readline.createInterface({ input: child.stderr });
    rlErr.on('line', (line) => {
      console.error(`${colorPrefix} ${line}`);
    });
  }

  child.on('error', (err) => {
    console.error(`${colorPrefix} Failed to start:`, err.message);
  });

  child.on('close', (code) => {
    if (code !== 0 && code !== null) {
      console.log(`${colorPrefix} exited with code ${code}`);
    }
  });

  return child;
}

ensureMysql(() => {
  const backendProcess = startProcess(
    'backend',
    '\x1b[36m[NODE-API]\x1b[0m',
    npmCmd,
    ['run', 'dev'],
    path.join(__dirname, 'backend')
  );

  const cvProcess = startProcess(
    'cv_backend',
    '\x1b[32m[FLASK-CV]\x1b[0m',
    pythonCmd,
    ['app.py'],
    path.join(__dirname, 'cv_backend'),
    false
  );

  const frontendProcess = startProcess(
    'frontend',
    '\x1b[35m[FRONTEND]\x1b[0m',
    npmCmd,
    ['run', 'dev'],
    path.join(__dirname, 'frontend')
  );

  let cleanedUp = false;
  function cleanup() {
    if (cleanedUp) return;
    cleanedUp = true;
    console.log('\n\x1b[33m[Shutting down Smart Dan Peti servers...]\x1b[0m');

    try {
      if (isWin) {
        if (backendProcess.pid) spawn('taskkill', ['/pid', backendProcess.pid, '/f', '/t']);
        if (cvProcess.pid) spawn('taskkill', ['/pid', cvProcess.pid, '/f', '/t']);
        if (frontendProcess.pid) spawn('taskkill', ['/pid', frontendProcess.pid, '/f', '/t']);
      } else {
        backendProcess.kill('SIGTERM');
        cvProcess.kill('SIGTERM');
        frontendProcess.kill('SIGTERM');
      }
    } catch (e) {}

    setTimeout(() => {
      process.exit(0);
    }, 400);
  }

  process.on('SIGINT', cleanup);
  process.on('SIGTERM', cleanup);
});
