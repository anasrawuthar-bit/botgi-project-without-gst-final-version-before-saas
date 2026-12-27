const express = require('express');
const cors = require('cors');
const fs = require('fs');
const path = require('path');
const os = require('os');
const QRCode = require('qrcode');
const puppeteer = require('puppeteer');
const { Client, LocalAuth, MessageMedia } = require('whatsapp-web.js');
const { LoadUtils } = require('whatsapp-web.js/src/util/Injected/Utils');

const PORT = parseInt(process.env.WA_BRIDGE_PORT || '3001', 10);
const CLIENT_ID = process.env.WA_CLIENT_ID || 'botgi_default';
const HEADLESS = String(process.env.WA_HEADLESS || 'true').toLowerCase() === 'true';
const AUTH_ROOT = process.env.WA_AUTH_ROOT
  ? path.resolve(process.env.WA_AUTH_ROOT)
  : path.join(os.homedir(), '.botgi_whatsapp_auth');

const BRIDGE_SECRET = (process.env.WA_BRIDGE_SECRET || '').trim();

const app = express();
app.use(cors());
// Parse larger Desk uploads only on their authenticated route.
const jsonBody = express.json({ limit: '1mb' });
app.use((req, res, next) => /^\/api\/chats\/[^/]+\/send-media$/.test(req.path)
  ? next() : jsonBody(req, res, next));

if (BRIDGE_SECRET) {
  app.use('/api', (req, res, next) => {
    if (req.path === '/health') {
      return next();
    }
    const provided = (req.get('x-bridge-secret') || '').trim();
    if (provided !== BRIDGE_SECRET) {
      return res.status(401).json({ ok: false, error: 'Unauthorized bridge request.' });
    }
    return next();
  });
}

let httpServer = null;
let waClient = null;
let waBrowser = null;
let latestQrDataUrl = null;
let qrIssuedAt = 0;
let qrRefreshAt = 0;
let latestLinkCode = '';
let lastError = '';
let lastStatus = 'idle';
let connected = false;
let initialized = false;
let initializing = false;
let restartTimer = null;
let clientGeneration = 0;

function localAuthDir() {
  return path.join(AUTH_ROOT, `session-${CLIENT_ID}`);
}

function clearSessionArtifacts() {
  const dir = localAuthDir();
  try {
    if (fs.existsSync(dir)) {
      fs.rmSync(dir, { recursive: true, force: true, maxRetries: 3, retryDelay: 500 });
    }
  } catch (_error) {
    // ignore Windows file lock errors during session reset
  }
}

function cleanStaleLocks() {
  const dir = localAuthDir();
  if (process.platform === 'win32') {
    try {
      require('child_process').execSync(
        'powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { ($_.CommandLine -like \'*botgi_whatsapp_auth*\' -or $_.Path -like \'*puppeteer*chrome*\') -and $_.Name -eq \'chrome.exe\' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"',
        { stdio: 'ignore', timeout: 5000 }
      );
    } catch (_e) {}
  }

  if (fs.existsSync(dir)) {
    const lockNames = ['lockfile', 'DevToolsActivePort', 'SingletonLock', 'SingletonCookie', 'SingletonSocket'];
    for (const name of lockNames) {
      const p = path.join(dir, name);
      try {
        if (fs.existsSync(p)) {
          fs.unlinkSync(p);
        }
      } catch (_err) {}
    }
  }
}

function cleanErrorMessage(error) {
  if (!error) return '';
  const msg = String(error.message || error || '').trim();
  const singleLine = msg.split('\n')[0].trim();
  return singleLine.replace(/[A-Za-z]:\\[^:\n\r\t]+/g, '').replace(/[\/\\][^\s:]+\.(js|ts|json)/g, '').trim();
}

function normalizeToDigits(rawPhone) {
  return String(rawPhone || '').replace(/\D+/g, '');
}

function toChatId(rawPhone, defaultCountryCode = '91') {
  let digits = normalizeToDigits(rawPhone);
  if (!digits) {
    return '';
  }
  if (digits.startsWith('00')) {
    digits = digits.slice(2);
  }
  if (digits.startsWith('0') && digits.length === 11) {
    digits = digits.slice(1);
  }
  if (digits.length === 10 && defaultCountryCode) {
    digits = `${defaultCountryCode}${digits}`;
  }
  return `${digits}@c.us`;
}

function serializeSendResult(response) {
  const rawId = response?.id;
  const messageId =
    (rawId && typeof rawId === 'object' && rawId._serialized) ||
    (typeof rawId === 'string' ? rawId : null);

  return {
    messageId,
    ack: response?.ack ?? null,
    timestamp: response?.timestamp ?? null,
    type: response?.type || null,
    from: response?.from || null,
    to: response?.to || null,
    fromMe: response?.fromMe ?? null,
    hasMedia: response?.hasMedia ?? null,
  };
}

function resetSessionState(status = 'idle') {
  latestQrDataUrl = null;
  latestLinkCode = '';
  lastError = '';
  lastStatus = status;
  connected = false;
  initialized = false;
}

// ============================================================================
// ANTI-BAN SAFEGUARDS: Human Typing Simulation & Inter-Message Rate Limiting
// ============================================================================

let dispatchQueue = Promise.resolve();
let lastDispatchTime = 0;

/**
 * Enqueue outgoing message dispatches into a sequential queue with randomized
 * inter-message cooldown (3000ms - 5500ms) to eliminate automated burst signatures.
 */
function enqueueDispatch(taskFn) {
  return new Promise((resolve, reject) => {
    dispatchQueue = dispatchQueue
      .then(async () => {
        const now = Date.now();
        const elapsed = now - lastDispatchTime;
        // Natural human cooldown between consecutive messages: 3.0s to 5.5s
        const minCooldown = Math.floor(Math.random() * 1000 + 1200);
        if (lastDispatchTime > 0 && elapsed < minCooldown) {
          const waitTime = minCooldown - elapsed;
          console.log(`[anti-ban] Inter-message cooldown: waiting ${waitTime}ms before dispatching next message...`);
          await new Promise((r) => setTimeout(r, waitTime));
        }

        try {
          const result = await taskFn();
          resolve(result);
        } catch (err) {
          reject(err);
        } finally {
          lastDispatchTime = Date.now();
        }
      })
      .catch((err) => {
        console.error('[anti-ban] Queue dispatch unexpected failure:', err);
      });
  });
}

/**
 * Simulates natural human presence and typing behavior before sending automated notifications.
 */
async function simulateHumanTyping(chatId, messageText = '') {
  if (!waClient) {
    return async () => {};
  }

  let chat = null;
  try {
    if (typeof waClient.sendPresenceAvailable === 'function') {
      waClient.sendPresenceAvailable().catch(() => {});
    }
  } catch (_e) {}

  try {
    if (typeof waClient.getChatById === 'function') {
      const chatPromise = waClient.getChatById(chatId).catch(() => null);
      const timeoutPromise = new Promise((resolve) => setTimeout(() => resolve(null), 1200));
      chat = await Promise.race([chatPromise, timeoutPromise]);
    }
    if (chat && typeof chat.sendStateTyping === 'function') {
      await chat.sendStateTyping().catch(() => {});
    }
  } catch (_e) {}

  const charLength = typeof messageText === 'string' ? messageText.length : 40;
  const baseDuration = Math.min(1800, Math.max(800, charLength * 15));
  const jitter = Math.floor(Math.random() * 400) + 200;
  const typingDuration = baseDuration + jitter;

  console.log(`[anti-ban] Simulating human typing (${typingDuration}ms) on ${chatId}...`);
  await new Promise((r) => setTimeout(r, typingDuration));

  return async () => {
    try {
      if (chat && typeof chat.clearState === 'function') {
        await chat.clearState().catch(() => {});
      }
    } catch (_e) {}
  };
}

function scheduleRestart(delayMs = 8000) {
  if (restartTimer) {
    return;
  }

  restartTimer = setTimeout(() => {
    restartTimer = null;
    // CRITICAL: Always pass false so saved login session is NOT wiped during automatic reconnects
    initializeClient(false).catch((error) => {
      const details = error && error.stack ? error.stack : String(error?.message || error);
      console.error('[bridge] Restart failure:', details);
      lastError = `Restart failed: ${cleanErrorMessage(error)}`;
    });
  }, delayMs);
}

async function closeClient() {
  if (takeoverInterval) {
    clearInterval(takeoverInterval);
    takeoverInterval = null;
  }

  if (!waClient) {
    cleanStaleLocks();
    return;
  }

  const client = waClient;
  waClient = null;

  let browserPid = null;
  try {
    browserPid = client.pupBrowser?.process()?.pid;
  } catch (_e) {}

  try {
    client.removeAllListeners();
    await client.destroy();
  } catch (_error) {
    // ignore destroy failures
  }

  if (browserPid && process.platform === 'win32') {
    try {
      require('child_process').execSync(`taskkill /PID ${browserPid} /T /F`, { stdio: 'ignore', timeout: 5000 });
    } catch (_e) {}
  }

  if (waBrowser) {
    try {
      await waBrowser.close();
    } catch (_error) {
      // ignore browser close failures
    }
    waBrowser = null;
  }

  cleanStaleLocks();
}

let takeoverInterval = null;

function ensureTakeoverWatcher() {
  if (takeoverInterval) return;
  takeoverInterval = setInterval(async () => {
    // Only monitor takeover if the client is connected and ready
    if (!connected || !waClient || !waClient.pupPage) return;
    try {
      const clicked = await waClient.pupPage.evaluate(() => {
        const buttons = Array.from(document.querySelectorAll('button, div[role="button"]'));
        for (const btn of buttons) {
          const text = (btn.innerText || btn.textContent || '').trim().toLowerCase();
          if (text === 'use here') {
            btn.click();
            return true;
          }
        }
        return false;
      });
      if (clicked) {
        console.log('[bridge] Automatically clicked "Use here" on WhatsApp Web popup!');
      }
    } catch (_) {}
  }, 3000);
}

async function autoDismissTakeover() {
  if (!waClient || !waClient.pupPage) return;
  try {
    const evalPromise = waClient.pupPage.evaluate(() => {
      let clicked = false;
      try {
        const socket = window.require ? window.require('WAWebSocketModel')?.Socket : null;
        if (socket && typeof socket.takeover === 'function') {
          socket.takeover();
          clicked = true;
        }
      } catch (_) {}

      const buttons = Array.from(document.querySelectorAll('button, div[role="button"]'));
      for (const btn of buttons) {
        const text = (btn.innerText || btn.textContent || '').trim().toLowerCase();
        if (text === 'use here') {
          btn.click();
          clicked = true;
          break;
        }
      }
      return clicked;
    });
    const timeoutPromise = new Promise((resolve) => setTimeout(() => resolve(false), 1500));
    const dismissed = await Promise.race([evalPromise, timeoutPromise]);
    if (dismissed) {
      console.log('[bridge] Automatically took over session and dismissed "Use here" prompt.');
    }
  } catch (_) {}
}

async function updateConnectedState() {
  if (!waClient || !initialized) {
    connected = false;
    return false;
  }

  try {
    const statePromise = waClient.getState();
    const timeoutPromise = new Promise((resolve) => setTimeout(() => resolve(null), 2500));
    const state = await Promise.race([statePromise, timeoutPromise]);
    connected = state === 'CONNECTED';
    if (state) {
      lastStatus = String(state).toLowerCase();
    }
    if (state === 'CONFLICT') {
      autoDismissTakeover().catch(() => {});
    }
    if (connected || state === 'PAIRING') {
      latestQrDataUrl = null;
    }
  } catch (_error) {
    connected = false;
  }

  return connected;
}

async function ensureWWebJSInjected() {
  if (!waClient || !waClient.pupPage) {
    return false;
  }

  try {
    const isReady = await waClient.pupPage.evaluate(() => {
      return (
        typeof window.WWebJS !== 'undefined' &&
        typeof window.WWebJS.getChat === 'function' &&
        typeof window.WWebJS.sendMessage === 'function'
      );
    });

    if (isReady) {
      return true;
    }

    console.log('[bridge] window.WWebJS missing or incomplete; injecting LoadUtils...');
    await waClient.pupPage.evaluate(LoadUtils);

    const verified = await waClient.pupPage.evaluate(() => {
      return (
        typeof window.WWebJS !== 'undefined' &&
        typeof window.WWebJS.getChat === 'function'
      );
    });

    if (verified) {
      console.log('[bridge] Successfully injected window.WWebJS.');
      return true;
    }
    return false;
  } catch (err) {
    console.warn('[bridge] Failed to ensure WWebJS injection:', err?.message || err);
    return false;
  }
}

async function createClient(generation) {
  const authStrategy = new LocalAuth({
    clientId: CLIENT_ID,
    dataPath: AUTH_ROOT,
  });

  // Windows lockfile safeguard: prevent unhandled EBUSY unlink crashes during session teardown
  const originalAuthLogout = typeof authStrategy.logout === 'function' ? authStrategy.logout.bind(authStrategy) : null;
  if (originalAuthLogout) {
    authStrategy.logout = async function () {
      try {
        await originalAuthLogout();
      } catch (err) {
        console.warn('[bridge] Swallowed LocalAuth logout lockfile error on Windows:', err?.message || err);
      }
    };
  }

  const client = new Client({
    authStrategy,
    authTimeoutMs: 60000,
    takeoverOnConflict: true,
    takeoverTimeoutMs: 1000,
    webVersionCache: {
      type: 'none',
    },
    userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36',
    puppeteer: {
      headless: HEADLESS ? 'new' : false,
      protocolTimeout: 300000,
      args: [
        '--no-sandbox',
        '--disable-setuid-sandbox',
        '--disable-dev-shm-usage',
        '--no-first-run',
        '--no-default-browser-check',
        '--disable-extensions',
        '--disable-session-crashed-bubble',
        '--hide-crash-restore-bubble',
        '--disable-features=IsolateOrigins,site-per-process',
        '--disable-site-isolation-trials',
      ],
    },
  });

  client.on('qr', async (qr) => {
    if (generation !== clientGeneration) {
      return;
    }

    try {
      const image = await QRCode.toDataURL(qr, { margin: 4, scale: 6 });
      if (generation !== clientGeneration || connected) return;
      latestQrDataUrl = image;
      qrIssuedAt = Date.now();
    } catch (error) {
      latestQrDataUrl = null;
      lastError = `QR encode failed: ${String(error?.message || error)}`;
    }

    latestLinkCode = '';
    connected = false;
    initialized = true;
    lastStatus = 'qr';
    if (!lastError.startsWith('QR encode failed:')) {
      lastError = '';
    }
  });

  client.on('authenticated', () => {
    if (generation !== clientGeneration) {
      return;
    }

    initialized = true;
    lastStatus = 'authenticated';
    latestQrDataUrl = null;
    lastError = '';
  });

  client.on('ready', () => {
    if (generation !== clientGeneration) {
      return;
    }

    connected = true;
    initialized = true;
    latestQrDataUrl = null;
    latestLinkCode = '';
    lastStatus = 'ready';
    lastError = '';
    ensureTakeoverWatcher();
  });

  client.on('loading_screen', (percent, message) => {
    if (generation !== clientGeneration || connected) {
      return;
    }

    initialized = true;
    lastStatus = `loading ${percent}%`;
    lastError = message ? `Loading WhatsApp Web: ${message}` : '';
  });

  client.on('auth_failure', (message) => {
    if (generation !== clientGeneration) {
      return;
    }

    resetSessionState('auth_failure');
    lastError = `Authentication failed: ${String(message || 'unknown error')}`;
    scheduleRestart(6000);
  });

  client.on('disconnected', (reason) => {
    if (generation !== clientGeneration) {
      return;
    }

    connected = false;
    initialized = false;
    latestQrDataUrl = null;
    latestLinkCode = '';
    lastStatus = 'disconnected';
    lastError = reason ? `Disconnected: ${reason}` : 'Disconnected from WhatsApp.';
    scheduleRestart(6000);
  });

  return client;
}

async function renderPdfFromUrl(url) {
  // 1. Check if the URL serves an existing direct PDF
  try {
    const res = await fetch(url, { signal: AbortSignal.timeout(10000) });
    if (res.ok) {
      const arrayBuf = await res.arrayBuffer();
      const buf = Buffer.from(arrayBuf);
      if (buf.slice(0, 5).toString('ascii') === '%PDF-') {
        return buf;
      }
    }
  } catch (_e) {
    // fallback to puppeteer print below
  }

  // 2. Render HTML webpage to PDF via dedicated headless browser
  const browser = await puppeteer.launch({
    headless: true,
    defaultViewport: null,
    args: [
      '--no-sandbox',
      '--disable-setuid-sandbox',
      '--disable-dev-shm-usage',
      '--disable-gpu',
      '--no-first-run',
      '--no-default-browser-check',
    ],
  });

  try {
    const page = await browser.newPage();
    try {
      await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 20000 });
      await new Promise((resolve) => setTimeout(resolve, 500));
      await page.emulateMediaType('print');
      const pdfData = await page.pdf({ format: 'A4', printBackground: true });
      return Buffer.isBuffer(pdfData) ? pdfData : Buffer.from(pdfData);
    } finally {
      try {
        await page.close();
      } catch (_error) {
        // ignore page close failure
      }
    }
  } finally {
    try {
      await browser.close();
    } catch (_error) {
      // ignore browser close failure
    }
  }
}

async function initializeClient(forceRecreate = false) {
  if (initializing) {
    return;
  }

  initializing = true;
  clientGeneration += 1;
  const generation = clientGeneration;

  try {
    if (forceRecreate) {
      await closeClient();
      clearSessionArtifacts();
      cleanStaleLocks();
      resetSessionState('restarted');
    }

    cleanStaleLocks();

    if (!waClient) {
      try {
        waClient = await createClient(generation);
        await waClient.initialize();
      } catch (initErr) {
        const msg = String(initErr?.message || initErr || '').toLowerCase();
        if (msg.includes('browser is already running')) {
          await closeClient();
          cleanStaleLocks();
          await new Promise((resolve) => setTimeout(resolve, 1000));
          waClient = await createClient(generation);
          await waClient.initialize();
        } else {
          throw initErr;
        }
      }
    }

    initialized = true;
    await updateConnectedState();
    if (!connected && !latestQrDataUrl) {
      lastStatus = 'awaiting_qr';
    }
  } catch (error) {
    connected = false;
    initialized = false;
    const details = error && error.stack ? error.stack : String(error?.message || error);
    lastError = `Initialize failed: ${cleanErrorMessage(error)}`;
    lastStatus = 'initialize_failed';
    console.error('[bridge] initialize error', details);
    await closeClient();

    const isAuthTimeout = String(error?.message || error).toLowerCase().includes('auth timeout');
    if (isAuthTimeout) {
      console.warn('[bridge] Auth timeout detected (stale/expired session). Clearing session artifacts for fresh QR login...');
      clearSessionArtifacts();
      cleanStaleLocks();
      resetSessionState('awaiting_qr');
      scheduleRestart(2000);
      return;
    }

    scheduleRestart(8000);
    throw error;
  } finally {
    initializing = false;
  }
}

app.get('/api/health', (req, res) => {
  res.json({
    ok: true,
    service: 'botgi-whatsapp-bridge',
    mode: 'whatsapp-web.js',
    clientId: CLIENT_ID,
    initialized,
    initializing,
    connected,
  });
});

app.get('/api/session/status', async (req, res) => {
  await updateConnectedState();
  res.set('Cache-Control', 'no-store');
  const idle = lastStatus === 'unpaired_idle';
  const expired = latestQrDataUrl && Date.now() - qrIssuedAt > 60000;
  if (!connected && (idle || expired || (lastStatus === 'unpaired' && !latestQrDataUrl))) {
    latestQrDataUrl = null;
    if (waClient?.pupPage && Date.now() - qrRefreshAt > 15000) {
      qrRefreshAt = Date.now();
      try {
        await waClient.pupPage.evaluate(() => {
          const state = window.require('WAWebSocketModel').Socket.state;
          if (['UNPAIRED', 'UNPAIRED_IDLE'].includes(state)) {
            window.require('WAWebCmd').Cmd.refreshQR();
          }
        });
      } catch (_) {
        lastError = 'QR refresh failed. Please try again.';
      }
    }
  }

  res.json({
    clientId: CLIENT_ID,
    mode: 'whatsapp-web.js',
    connected,
    initialized,
    initializing,
    status: lastStatus,
    qrAvailable: Boolean(latestQrDataUrl),
    qrDataUrl: latestQrDataUrl,
    linkCode: latestLinkCode,
    lastError,
  });
});

app.post('/api/session/logout', async (req, res) => {
  try {
    if (waClient) {
      try {
        await waClient.logout();
      } catch (_error) {
        // fallback to destroy below
      }
    }

    await closeClient();
    clearSessionArtifacts();
    resetSessionState('logged_out');
    await initializeClient(false);

    return res.json({
      ok: true,
      message: 'Logout requested. Reinitializing session for new QR login.',
    });
  } catch (error) {
    const details = error && error.message ? error.message : String(error);
    lastError = `Logout failed: ${cleanErrorMessage(error)}`;
    return res.status(503).json({
      ok: false,
      message: cleanErrorMessage(error),
      status: lastStatus,
      lastError,
    });
  }
});

app.post('/api/session/restart', async (req, res) => {
  try {
    await initializeClient(true);
    return res.json({
      ok: true,
      message: 'Restart requested.',
    });
  } catch (error) {
    const details = error && error.message ? error.message : String(error);
    lastError = `Restart failed: ${cleanErrorMessage(error)}`;
    return res.status(503).json({
      ok: false,
      message: cleanErrorMessage(error),
      status: lastStatus,
      lastError,
    });
  }
});

app.post('/api/messages/send', async (req, res) => {
  if (!waClient) {
    return res.status(503).json({
      ok: false,
      message: 'WhatsApp client is not initialized yet.',
    });
  }

  await updateConnectedState();
  if (!connected) {
    return res.status(503).json({
      ok: false,
      message: 'WhatsApp is not connected. Scan QR first.',
    });
  }

  const to = req.body?.to;
  const message = String(req.body?.message || '').trim();

  if (!to || !message) {
    return res.status(400).json({
      ok: false,
      message: 'Both to and message are required.',
    });
  }

  const chatId = toChatId(to);
  if (!chatId) {
    return res.status(400).json({
      ok: false,
      message: 'Invalid phone number.',
    });
  }

  return enqueueDispatch(async () => {
    await ensureWWebJSInjected();

    const clearTyping = await simulateHumanTyping(chatId, message);
    try {
      let response;
      try {
        response = await waClient.sendMessage(chatId, message);
      } catch (sendErr) {
        const errStr = String(sendErr?.message || sendErr);
        if (errStr.includes('getChat') || errStr.includes('WWebJS') || errStr.includes('undefined')) {
          console.warn('[bridge] send error encountered, re-injecting and retrying once:', errStr);
          await ensureWWebJSInjected();
          response = await waClient.sendMessage(chatId, message);
        } else {
          throw sendErr;
        }
      }

      await clearTyping();
      const delivery = serializeSendResult(response);
      return res.json({
        ok: true,
        to: chatId,
        messageId: delivery.messageId,
        delivery,
        response,
      });
    } catch (error) {
      await clearTyping();
      const details = error && error.message ? error.message : String(error);
      lastError = `Send failed: ${cleanErrorMessage(error)}`;
      return res.status(500).json({
        ok: false,
        message: cleanErrorMessage(error),
      });
    }
  });
});

app.post('/api/messages/send-pdf', async (req, res) => {
  if (!waClient) {
    return res.status(503).json({
      ok: false,
      message: 'WhatsApp client is not initialized yet.',
    });
  }

  await updateConnectedState();
  if (!connected) {
    return res.status(503).json({
      ok: false,
      message: 'WhatsApp is not connected. Scan QR first.',
    });
  }

  const to = req.body?.to;
  const pdfUrl = String(req.body?.pdf_url || '').trim();
  const caption = String(req.body?.caption || '').trim();
  const filename = String(req.body?.filename || '').trim() || 'job-ticket.pdf';

  if (!to || !pdfUrl) {
    return res.status(400).json({
      ok: false,
      message: 'Both to and pdf_url are required.',
    });
  }

  const chatId = toChatId(to);
  if (!chatId) {
    return res.status(400).json({
      ok: false,
      message: 'Invalid phone number.',
    });
  }

  return enqueueDispatch(async () => {
    await ensureWWebJSInjected();

    const clearTyping = await simulateHumanTyping(chatId, caption || filename);
    try {
      const pdfBuffer = await renderPdfFromUrl(pdfUrl);
      const media = new MessageMedia('application/pdf', pdfBuffer.toString('base64'), filename);
      const options = {
        caption: caption || '',
        sendMediaAsDocument: true,
      };
      let response;
      let mediaSent = false;
      try {
        response = await waClient.sendMessage(chatId, media, options);
        mediaSent = true;
      } catch (sendErr) {
        const errStr = String(sendErr?.message || sendErr);
        console.warn('[bridge] send-pdf media error:', errStr);
        if (errStr.includes('getChat') || errStr.includes('WWebJS') || errStr.includes('Execution context was destroyed')) {
          console.warn('[bridge] send-pdf re-injecting scripts and retrying once...');
          await ensureWWebJSInjected();
          try {
            response = await waClient.sendMessage(chatId, media, options);
            mediaSent = true;
          } catch (_retryErr) {
            // fall through to text fallback below
          }
        }
      }

      if (!mediaSent) {
        console.warn('[bridge] send-pdf falling back to text notification with receipt link...');
        const textFallback = caption || `Job Ticket receipt: ${pdfUrl}`;
        response = await waClient.sendMessage(chatId, textFallback);
      }

      await clearTyping();
      const delivery = serializeSendResult(response);
      return res.json({
        ok: true,
        to: chatId,
        messageId: delivery.messageId,
        delivery,
        response,
      });
    } catch (error) {
      await clearTyping();
      const details = error && error.stack ? error.stack : (error && error.message ? error.message : String(error));
      console.error('[bridge] send-pdf fatal error:', details);
      lastError = `Send PDF failed: ${cleanErrorMessage(error)}`;
      return res.status(500).json({
        ok: false,
        message: cleanErrorMessage(error),
      });
    }
  });
});

// ============================================================================
// WHATSAPP INBOX & CHAT DESK ENDPOINTS
// ============================================================================

app.get('/api/chats', async (req, res) => {
  if (!waClient) {
    return res.status(503).json({ ok: false, message: 'WhatsApp client is not initialized.', chats: [] });
  }

  await updateConnectedState();
  if (!connected) {
    return res.status(503).json({ ok: false, message: 'WhatsApp is not connected. Scan QR first.', chats: [] });
  }

  try {
    const rawChats = await waClient.getChats();

    // Resolve LID identities to actual phone numbers in puppeteer
    let lidMap = {};
    try {
      const lidIds = rawChats
        .filter((c) => c.id?._serialized && c.id._serialized.endsWith('@lid'))
        .map((c) => c.id._serialized);

      if (lidIds.length > 0 && waClient.pupPage) {
        lidMap = await waClient.pupPage.evaluate((ids) => {
          const map = {};
          try {
            const widFactory = window.require('WAWebWidFactory');
            const apiContact = window.require('WAWebApiContact');
            const contactColl = window.require('WAWebCollections')?.Contact;
            for (const id of ids) {
              try {
                const wid = widFactory.createWidFromWidLike(id);
                const alt = apiContact ? apiContact.getAlternateUserWid(wid) : null;
                if (alt && alt._serialized && alt._serialized.endsWith('@c.us')) {
                  map[id] = alt.user;
                  continue;
                }
                const contact = contactColl ? contactColl.get(id) : null;
                if (contact && contact.phoneNumber) {
                  const cleaned = String(contact.phoneNumber).replace(/\D+/g, '');
                  if (cleaned) map[id] = cleaned;
                }
              } catch (_) {}
            }
          } catch (_) {}
          return map;
        }, lidIds);
      }
    } catch (_e) {
      // ignore LID resolution failure
    }

    const chats = rawChats.map((c) => {
      const lastMsg = c.lastMessage;
      let lastMsgText = '';
      if (lastMsg) {
        lastMsgText = lastMsg.body || (lastMsg.hasMedia ? `[${lastMsg.type || 'Attachment'}]` : '');
      }

      const serialized = c.id?._serialized || '';
      const isGroup = Boolean(c.isGroup) || serialized.endsWith('@g.us');
      const isChannel = serialized.endsWith('@newsletter');
      let phone = '';
      let chatType = 'user';

      if (isGroup) {
        chatType = 'group';
        phone = '';
      } else if (isChannel) {
        chatType = 'channel';
        phone = '';
      } else if (serialized.endsWith('@c.us')) {
        phone = c.id.user || '';
        chatType = 'user';
      } else if (serialized.endsWith('@lid')) {
        phone = lidMap[serialized] || '';
        chatType = phone ? 'user' : 'business_lid';
      } else {
        phone = c.id?.user || '';
      }

      return {
        id: serialized,
        name: c.name || c.formattedTitle || (phone ? `+${phone}` : 'Unknown'),
        phone,
        chatType,
        isGroup,
        isChannel,
        unreadCount: c.unreadCount || 0,
        timestamp: c.timestamp ? c.timestamp * 1000 : (lastMsg?.timestamp ? lastMsg.timestamp * 1000 : Date.now()),
        archived: Boolean(c.archived),
        pinned: Boolean(c.pinned),
        lastMessage: lastMsg
          ? {
              id: lastMsg.id?._serialized,
              body: lastMsgText,
              fromMe: Boolean(lastMsg.fromMe),
              timestamp: lastMsg.timestamp ? lastMsg.timestamp * 1000 : Date.now(),
              type: lastMsg.type,
              hasMedia: Boolean(lastMsg.hasMedia),
              ack: lastMsg.ack ?? 0,
            }
          : null,
      };
    });

    // Sort recent chats first
    chats.sort((a, b) => b.timestamp - a.timestamp);
    return res.json({ ok: true, count: chats.length, chats: chats.slice(0, 100) });
  } catch (error) {
    console.error('[bridge] getChats error:', error?.message || error);
    return res.status(500).json({ ok: false, message: error?.message || String(error), chats: [] });
  }
});

app.get('/api/chats/:chatId/messages', async (req, res) => {
  if (!waClient) {
    return res.status(503).json({ ok: false, message: 'WhatsApp client is not initialized.', messages: [] });
  }

  await updateConnectedState();
  if (!connected) {
    return res.status(503).json({ ok: false, message: 'WhatsApp is not connected. Scan QR first.', messages: [] });
  }

  const chatId = req.params.chatId;
  const limit = Math.min(Math.max(parseInt(req.query.limit || '50', 10), 1), 100);

  try {
    const chat = await waClient.getChatById(chatId);
    if (!chat) {
      return res.status(404).json({ ok: false, message: 'Chat not found.', messages: [] });
    }

    const rawMessages = await chat.fetchMessages({ limit });
    const messages = rawMessages.map((m) => {
      return {
        id: m.id._serialized,
        chatId: m.fromMe ? m.to : m.from,
        fromMe: Boolean(m.fromMe),
        from: m.from,
        to: m.to,
        author: m.author || null,
        body: m.body || '',
        timestamp: m.timestamp ? m.timestamp * 1000 : Date.now(),
        type: m.type,
        hasMedia: Boolean(m.hasMedia),
        ack: m.ack ?? 0, // -1=error, 0=pending, 1=sent, 2=delivered, 3=read
      };
    });

    return res.json({ ok: true, count: messages.length, messages });
  } catch (error) {
    console.error('[bridge] fetchMessages error:', error?.message || error);
    return res.status(500).json({ ok: false, message: error?.message || String(error), messages: [] });
  }
});

async function sendDeskMessage(req, res) {
  if (!waClient) {
    return res.status(503).json({ ok: false, message: 'WhatsApp client is not initialized.' });
  }

  await updateConnectedState();
  if (!connected) {
    return res.status(503).json({ ok: false, message: 'WhatsApp is not connected. Scan QR first.' });
  }

  const chatId = req.params.chatId;
  const message = String(req.body?.message || '').trim();
  const rawPhone = String(req.body?.phone || '').trim();

  let media;
  if (req.path.endsWith('/send-media')) {
    const { data, mime, filename } = req.body || {};
    if (typeof data !== 'string' || !data || data.length > 22400000 ||
        typeof mime !== 'string' || !/^[a-z0-9.+-]+\/[a-z0-9.+-]+$/i.test(mime) ||
        typeof filename !== 'string' || !filename || /[\r\n]/.test(filename)) {
      return res.status(400).json({ ok: false, message: 'Invalid attachment.' });
    }
    media = new MessageMedia(mime, data, filename);
  }
  if (!message && !media) {
    return res.status(400).json({ ok: false, message: 'Message text is required.' });
  }

  // Multi-device target resolution:
  // Individual user contacts must be sent to <digits>@c.us so WhatsApp routes and delivers them.
  // Sending directly to a raw @lid leaves messages stalled in local ack: 0 (pending outbox).
  let targetChatId = chatId;
  if (chatId.endsWith('@lid')) {
    let resolvedPhone = rawPhone ? normalizeToDigits(rawPhone) : '';
    if (!resolvedPhone && waClient.pupPage) {
      try {
        resolvedPhone = await waClient.pupPage.evaluate((lid) => {
          try {
            const widFactory = window.require('WAWebWidFactory');
            const apiContact = window.require('WAWebApiContact');
            const contactColl = window.require('WAWebCollections')?.Contact;
            const wid = widFactory.createWidFromWidLike(lid);
            const alt = apiContact ? apiContact.getAlternateUserWid(wid) : null;
            if (alt && alt._serialized && alt._serialized.endsWith('@c.us')) {
              return alt.user;
            }
            const contact = contactColl ? contactColl.get(lid) : null;
            if (contact && contact.phoneNumber) {
              return String(contact.phoneNumber).replace(/\D+/g, '');
            }
          } catch (_) {}
          return '';
        }, chatId);
      } catch (_) {}
    }
    if (resolvedPhone) {
      targetChatId = `${resolvedPhone}@c.us`;
      console.log(`[bridge] Resolved desk chat LID ${chatId} -> destination JID ${targetChatId}`);
    }
  }

  try {
    if (typeof waClient.sendPresenceAvailable === 'function') {
      waClient.sendPresenceAvailable().catch(() => {});
    }

    let response;
    try {
      response = await waClient.sendMessage(targetChatId, media || message, media ? { caption: message } : {});
    } catch (sendErr) {
      const errStr = String(sendErr?.message || sendErr);
      if (errStr.includes('getChat') || errStr.includes('WWebJS') || errStr.includes('undefined')) {
        console.warn('[bridge] Desk send error encountered, re-injecting and retrying once:', errStr);
        await ensureWWebJSInjected();
        response = await waClient.sendMessage(targetChatId, media || message, media ? { caption: message } : {});
      } else {
        throw sendErr;
      }
    }

    if (!response?.id || response.ack === -1) {
      return res.status(502).json({ ok: false, message: 'WhatsApp did not confirm the send. Check the chat before retrying.' });
    }
    const delivery = serializeSendResult(response);
    return res.json({
      ok: true,
      messageId: delivery.messageId,
      delivery,
      msg: {
        id: delivery.messageId,
        chatId,
        fromMe: true,
        body: message,
        timestamp: Date.now(),
        type: 'chat',
        ack: delivery.ack ?? 1,
      },
    });
  } catch (error) {
    const details = error && error.message ? error.message : String(error);
    console.error(`[bridge] Desk send to ${targetChatId} failed:`, details);
    return res.status(500).json({ ok: false, message: details });
  }
}
app.post('/api/chats/:chatId/send', sendDeskMessage);
app.post('/api/chats/:chatId/send-media', express.json({ limit: '23mb' }), sendDeskMessage);

app.post('/api/chats/:chatId/mark-read', async (req, res) => {
  if (!waClient || !connected) {
    return res.json({ ok: false, message: 'Not connected' });
  }

  try {
    const chat = await waClient.getChatById(req.params.chatId);
    if (chat) {
      await chat.sendSeen();
    }
    return res.json({ ok: true });
  } catch (error) {
    return res.json({ ok: false, message: error?.message || String(error) });
  }
});

app.get('/api/debug/screenshot', async (req, res) => {
  if (!waClient || !waClient.pupPage) {
    return res.status(500).send('No pupPage');
  }
  try {
    const buf = await waClient.pupPage.screenshot({ fullPage: false });
    res.setHeader('Content-Type', 'image/png');
    return res.send(buf);
  } catch (err) {
    return res.status(500).send(err.message);
  }
});

app.post('/api/session/takeover', async (req, res) => {
  if (!waClient || !waClient.pupPage) {
    return res.status(503).json({ ok: false, message: 'No pupPage' });
  }
  try {
    const clicked = await waClient.pupPage.evaluate(() => {
      const buttons = Array.from(document.querySelectorAll('button, div[role="button"]'));
      for (const btn of buttons) {
        const text = (btn.innerText || btn.textContent || '').trim().toLowerCase();
        if (text === 'use here') {
          btn.click();
          return true;
        }
      }
      return false;
    });
    return res.json({ ok: true, clicked });
  } catch (err) {
    return res.status(500).json({ ok: false, error: err.message });
  }
});

function startServer() {
  if (httpServer) {
    return httpServer;
  }

  httpServer = app.listen(PORT, () => {
    console.log(
      `WhatsApp bridge listening on port ${PORT} (mode=whatsapp-web.js, clientId=${CLIENT_ID}, headless=${HEADLESS})`
    );
    initializeClient(false).catch(() => {
      // initialization errors are already stored in bridge state
    });
  });

  return httpServer;
}

async function stopServer() {
  if (restartTimer) {
    clearTimeout(restartTimer);
    restartTimer = null;
  }

  await closeClient();

  if (!httpServer) {
    return;
  }

  await new Promise((resolve) => {
    httpServer.close(() => resolve());
  });
  httpServer = null;
}

process.on('uncaughtException', (err) => {
  console.error('[bridge] Uncaught exception captured (prevented crash):', err?.message || err);
});

process.on('unhandledRejection', (reason) => {
  console.error('[bridge] Unhandled rejection captured (prevented crash):', reason?.message || reason);
});

if (require.main === module) {
  startServer();

  const shutdown = () => {
    stopServer().finally(() => process.exit(0));
  };

  process.on('SIGINT', shutdown);
  process.on('SIGTERM', shutdown);
}

module.exports = {
  app,
  startServer,
  stopServer,
};
