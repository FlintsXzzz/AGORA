const { Client, LocalAuth } = require('whatsapp-web.js');
const qrcode = require('qrcode-terminal');
const fs = require('fs');
const path = require('path');
const axios = require('axios');
const FormData = require('form-data');
const { buildIdempotencyKey, maskPhone } = require('./receiptPayload');

const SESSION_DIR = process.env.WWEBJS_SESSION_DIR || path.resolve(process.cwd(), '.wwebjs_auth');
const AI_ENGINE_BASE_URL = process.env.AI_ENGINE_BASE_URL || 'http://ai-engine:8000';
const AI_ENGINE_URL = `${AI_ENGINE_BASE_URL}/extract-receipt`;
const SAVE_TRANSACTION_URL = `${AI_ENGINE_BASE_URL}/transactions`;

// Shared secret for the AI Engine. When unset the engine runs open
// (trusted-network / dev mode) and sends no auth header.
const AI_ENGINE_TOKEN = process.env.AI_ENGINE_TOKEN;
const AI_ENGINE_HEADERS = AI_ENGINE_TOKEN ? { 'X-AI-Engine-Token': AI_ENGINE_TOKEN } : {};
if (!AI_ENGINE_TOKEN) {
    console.warn('⚠️ AI_ENGINE_TOKEN tidak diset: AI Engine tanpa autentikasi (hanya untuk jaringan tepercaya).');
}

fs.mkdirSync(SESSION_DIR, { recursive: true });

const { parseReceiptPayload, isSessionError, safeReply } = require('./receiptPayload');

console.log('🔄 Menginisialisasi sistem RapiKas WhatsApp Gateway...');
console.log(`📁 Menyimpan sesi WhatsApp di: ${SESSION_DIR}`);

// Puppeteer/Chromium executable detection for Windows hosts (use system Chrome/Edge if available)
const possibleChromePaths = [
    'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
    'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
    'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe'
];
let chromeExecutable = null;
for (const p of possibleChromePaths) {
    if (fs.existsSync(p)) {
        chromeExecutable = p;
        break;
    }
}

const puppeteerOptions = {
    // Use headful mode when attaching to system Chrome on Windows to avoid early-frame issues
    headless: chromeExecutable ? false : true,
    args: [
        '--no-sandbox',
        '--disable-setuid-sandbox',
        '--disable-dev-shm-usage',
        '--disable-accelerated-2d-canvas',
        '--no-first-run',
        '--no-zygote',
        '--single-process',
        '--disable-gpu',
        '--disable-software-rasterizer'
    ],
    timeout: 60000
};

if (chromeExecutable) {
    console.log('ℹ️ Using system browser at', chromeExecutable);
    puppeteerOptions.executablePath = chromeExecutable;
} else if (process.env.PUPPETEER_EXECUTABLE_PATH) {
    console.log('ℹ️ Using PUPPETEER_EXECUTABLE_PATH:', process.env.PUPPETEER_EXECUTABLE_PATH);
    puppeteerOptions.executablePath = process.env.PUPPETEER_EXECUTABLE_PATH;
} else {
    console.warn('⚠️ No system browser detected. To run the WhatsApp gateway on Windows either install Chrome/Edge, set PUPPETEER_EXECUTABLE_PATH, or install the "puppeteer" package to provide a Chromium binary.');
}

const client = new Client({
    authStrategy: new LocalAuth({ dataPath: SESSION_DIR }),
    puppeteer: puppeteerOptions
});

client.on('qr', (qr) => {
    console.log('\n======================================================');
    console.log('📱 ACTION REQUIRED: SCAN QR CODE DI BAWAH INI');
    console.log('======================================================\n');
    qrcode.generate(qr, { small: true });
    console.log('\nPetunjuk: Buka WhatsApp > Linked Devices > Link a Device > Arahkan kamera ke layar ini.\n');
});

client.on('authenticated', () => {
    console.log('✅ Autentikasi berhasil! Sesi tersimpan dengan aman.');
});

client.on('auth_failure', msg => {
    console.error('❌ Gagal mengautentikasi bot:', msg);
});

client.on('ready', () => {
    console.log('\n======================================================');
    console.log('🤖 RAPIKAS BOT ONLINE & SIAP DIGUNAKAN!');
    console.log('======================================================\n');
    console.log(`🟢 Session aktif tersimpan di: ${SESSION_DIR}`);
    console.log('Menunggu pesan masuk...');
});

client.on('disconnected', async (reason) => {
    console.warn('⚠️ Bot terputus dari WhatsApp. Alasan:', reason);

    if (reason && !String(reason).toLowerCase().includes('auth')) {
        console.log('🔄 Menutup client dan menghubungkan ulang dalam 5 detik...');
        try {
            await client.destroy();
        } catch (err) {
            console.error('Gagal menutup sesi:', err);
        }
        setTimeout(() => client.initialize().catch((err) => console.error('❌ Gagal menginisialisasi client:', err && err.message ? err.message : err)), 5000);
    }
});

client.on('message', async msg => {
    // Ignore group messages: msg.from is the group id (@g.us), not a
    // user number, so user lookup would fail and the unregistered-user
    // reply would spam the group.
    if (msg.from && msg.from.endsWith('@g.us')) {
        return;
    }

    const sender = msg.from;
    const body = (msg.body || '').trim();

    if (body === '!ping') {
        console.log(`[${new Date().toLocaleTimeString()}] Menerima perintah !ping dari ${sender}`);
        await safeReply(msg, 'pong! 🏓 Sistem RapiKas berjalan dengan baik. Silakan kirimkan foto struk Anda.');
        return;
    }

    // Plain-text recording: "Beli 2 gula @12000", "Jual kopi 15000".
    // Parsed deterministically by the engine (/record-text); ambiguous
    // text is rejected there with a format hint, never guessed.
    if (body && !msg.hasMedia) {
        const phoneNumber = sender.replace('@c.us', '');
        let userData = null;
        try {
            const userResp = await axios.get(`${AI_ENGINE_BASE_URL}/users/by-whatsapp/${phoneNumber}`, { headers: AI_ENGINE_HEADERS });
            userData = userResp.data;
        } catch (err) {
            if (err.response && err.response.status === 404) {
                await safeReply(msg, '⚠️ Nomor Anda belum terdaftar dalam sistem. Silakan hubungi admin untuk mendaftar.');
                return;
            }
            console.error('Error checking user:', err.message);
            await safeReply(msg, '❌ Terjadi kesalahan saat memverifikasi nomor Anda.');
            return;
        }

        try {
            const resp = await axios.post(
                `${AI_ENGINE_BASE_URL}/record-text`,
                { tenant_id: userData.tenant_id, user_id: userData.user_id, text: body },
                { headers: AI_ENGINE_HEADERS, timeout: 30000 }
            );
            const tx = resp.data.transaction || {};
            const itemText = (resp.data.parsed?.items || []).map((i) => `${i.quantity}x ${i.item}`).join(', ');
            await safeReply(msg, `✅ Tercatat: ${itemText} — Rp ${Number(tx.amount || 0).toLocaleString('id-ID')}`);
        } catch (err) {
            if (err.response && err.response.status === 400) {
                await safeReply(msg, `⚠️ ${err.response.data?.detail || 'Format tidak dikenali.'}`);
            } else {
                console.error('Error recording text transaction:', err.message);
                await safeReply(msg, '❌ Gagal mencatat transaksi dari teks. Silakan coba lagi atau kirim foto struk.');
            }
        }
        return;
    }

    if (msg.hasMedia) {
        const phoneNumber = sender.replace('@c.us', '');
        console.log(`\n[${new Date().toLocaleTimeString()}] Menerima pesan berisi media dari ${maskPhone(phoneNumber)}`);
        let userData = null;
        try {
            const userResp = await axios.get(`${AI_ENGINE_BASE_URL}/users/by-whatsapp/${phoneNumber}`, { headers: AI_ENGINE_HEADERS });
            userData = userResp.data;
        } catch (err) {
            if (err.response && err.response.status === 404) {
                await safeReply(msg, '⚠️ Nomor Anda belum terdaftar dalam sistem. Silakan hubungi admin untuk mendaftar.');
                return;
            }
            console.error('Error checking user:', err.message);
            await safeReply(msg, '❌ Terjadi kesalahan saat memverifikasi nomor Anda.');
            return;
        }

        console.log(`✅ User diverifikasi: tenant ditemukan=${Boolean(userData.tenant_id)}, role=${userData.role ? 'set' : 'unset'}`);

        // Helper: kirim buffer ke AI Engine sebagai multipart/form-data
        async function sendBufferToAI(buffer, mimetype, filename) {
            const form = new FormData();
            form.append('file', buffer, { filename, contentType: mimetype });

            const resp = await axios.post(AI_ENGINE_URL, form, {
                headers: { ...form.getHeaders(), ...AI_ENGINE_HEADERS },
                timeout: 120000
            });

            return resp.data;
        }

        // Helper: simpan transaksi ke service penyimpanan
        async function saveTransactionToStore(payload, idempotencyKey) {
            const headers = { ...AI_ENGINE_HEADERS };
            if (idempotencyKey) {
                headers['Idempotency-Key'] = idempotencyKey;
            }
            const resp = await axios.post(SAVE_TRANSACTION_URL, payload, { timeout: 120000, headers });
            return resp.data;
        }

        let media;
        try {
            media = await msg.downloadMedia();
        } catch (mediaError) {
            console.error('❌ Error saat mengunduh media:', mediaError && mediaError.stack ? mediaError.stack : mediaError);

            // Only downloadMedia failures can indicate a dead WhatsApp
            // session. AI-engine/transport errors must never destroy
            // the client (previously any error mentioning auth/session
            // anywhere in the pipeline restarted the whole gateway).
            if (isSessionError(mediaError)) {
                await safeReply(msg, '⚠️ Terjadi masalah autentikasi sesi. Mencoba memulai ulang sesi...');
                try {
                    await client.destroy();
                } catch (e) {
                    // ignore
                }
                setTimeout(() => client.initialize().catch((err) => console.error('❌ Gagal menginisialisasi client:', err && err.message ? err.message : err)), 2000);
            } else {
                await safeReply(msg, '❌ Terjadi kesalahan saat mengunduh gambar. Silakan coba lagi.');
            }
            return;
        }

        if (!media || !media.mimetype || !media.mimetype.startsWith('image/')) {
            await safeReply(msg, '⚠️ Format tidak didukung. Harap kirimkan file berupa gambar/foto struk.');
            return;
        }

        try {
            await safeReply(msg, '⏳ Menerima gambar struk. Sedang mengekstrak data...');

            const buffer = Buffer.from(media.data, 'base64');
            const extension = media.mimetype === 'image/png' ? 'png' : (media.mimetype === 'image/webp' ? 'webp' : 'jpg');
            const filename = `receipt_${Date.now()}.${extension}`;

            console.log('➡️ Mengirim gambar ke AI Engine untuk diproses...');
            const aiData = await sendBufferToAI(buffer, media.mimetype, filename);

            // Log only non-sensitive shape: full OCR payloads contain
            // merchant/notes text that should not end up in logs.
            const ocrData = (aiData && aiData.data) || {};
            const ocrItems = Array.isArray(ocrData.items) ? ocrData.items : [];
            const ocrFields = ['merchant_name', 'total_amount', 'currency', 'category', 'transaction_date', 'payment_method']
                .filter((key) => ocrData[key] !== undefined && ocrData[key] !== null);
            console.log('✅ AI Engine merespons:', { status: aiData && aiData.status, items: ocrItems.length, usableFields: ocrFields.length });

            const parsedReceipt = parseReceiptPayload(aiData.data);
            const saveTransactionPayload = {
                tenant_id: userData.tenant_id,
                user_id: userData.user_id,
                source: 'whatsapp',
                receipt_filename: aiData.filename || filename,
                items: parsedReceipt.items,
                total_amount: parsedReceipt.total_amount,
                receipt_data: aiData.data,
                notes: `Receipt processed from WhatsApp at ${new Date().toISOString()}`
            };

            const messageId = (msg.id && (msg.id._serialized || msg.id.id)) || null;
            const idempotencyKey = buildIdempotencyKey(messageId, phoneNumber);
            const saveResp = await saveTransactionToStore(saveTransactionPayload, idempotencyKey);

            const transactionId = saveResp?.transaction?.transaction_id || saveResp?.transaction_id || 'unknown';
            console.log('✅ Transaksi berhasil disimpan:', transactionId);

            await safeReply(msg, `✅ Berhasil diproses AI Engine.\nFile terdeteksi: ${aiData.filename || filename}\nStatus: ${aiData.status || 'ok'}\nTransaksi tersimpan dengan ID: ${transactionId}`);
        } catch (error) {
            console.error('❌ Error saat memproses media:', error && error.stack ? error.stack : error);

            // Relay FastAPI error messages back to the user. Session
            // recovery is scoped to downloadMedia above — AI/transport
            // failures here must not destroy the WhatsApp client.
            if (error.response && error.response.data && error.response.data.detail) {
                await safeReply(msg, `⚠️ Gagal memproses struk: ${error.response.data.detail}`);
                return;
            }

            await safeReply(msg, '❌ Terjadi kesalahan saat meneruskan gambar atau menyimpan transaksi. Silakan coba lagi.');
        }
    }
});

client.initialize().catch((err) => console.error('❌ Gagal menginisialisasi client:', err && err.message ? err.message : err));