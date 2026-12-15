// Pure helpers for the WhatsApp gateway: receipt payload normalization
// and session-error classification. Extracted from index.js so they can
// be unit-tested with node --test without loading
// whatsapp-web.js/puppeteer or starting a client.

function normalizeReceiptItems(payload) {
    if (Array.isArray(payload)) {
        return payload.map((item, index) => ({
            item: item.item || item.name || `item_${index + 1}`,
            quantity: Number(item.quantity || item.qty || 1),
            price: Number(item.price || item.amount || 0)
        }));
    }

    if (payload && typeof payload === 'object' && Array.isArray(payload.items)) {
        return payload.items.map((item, index) => ({
            item: item.item || item.name || `item_${index + 1}`,
            quantity: Number(item.quantity || item.qty || 1),
            price: Number(item.price || item.amount || 0)
        }));
    }

    return [];
}

function parseReceiptPayload(rawPayload) {
    if (!rawPayload) {
        return { items: [], total_amount: 0 };
    }

    if (typeof rawPayload === 'string') {
        const cleaned = rawPayload.replace(/```json|```/g, '').trim();

        try {
            const parsed = JSON.parse(cleaned);
            const items = normalizeReceiptItems(parsed);
            const totalAmount = Number(parsed.total_amount || parsed.totalAmount || 0);

            return {
                items,
                total_amount: totalAmount || items.reduce((sum, item) => sum + (item.price || 0) * (item.quantity || 1), 0)
            };
        } catch (error) {
            return { items: [], total_amount: 0 };
        }
    }

    if (Array.isArray(rawPayload) || (rawPayload && typeof rawPayload === 'object')) {
        const items = normalizeReceiptItems(rawPayload);
        const totalAmount = Number(rawPayload.total_amount || rawPayload.totalAmount || 0);

        return {
            items,
            total_amount: totalAmount || items.reduce((sum, item) => sum + (item.price || 0) * (item.quantity || 1), 0)
        };
    }

    return { items: [], total_amount: 0 };
}

// Deterministic idempotency key for a saved transaction: the same
// WhatsApp message (from the same number) always maps to the same key,
// so retries after a timeout cannot insert the transaction twice.
// encodeURIComponent keeps the value header-safe and collision-resistant
// (distinct ids cannot collapse into the same key). Missing message id
// (e.g. odd message shapes) yields null so the caller sends no header.
function buildIdempotencyKey(messageId, phoneNumber) {
    if (!messageId) {
        return null;
    }

    const suffix = phoneNumber ? `:${phoneNumber}` : '';
    return `wa-${encodeURIComponent(String(messageId) + suffix)}`.slice(0, 255);
}

// Mask a phone number for logs: keep only the last two digits.
// Non-strings (null, objects, numbers) are reduced to a safe token
// rather than stringified, so no PII can leak through coercion.
function maskPhone(phone) {
    if (typeof phone !== 'string') {
        return 'unknown';
    }
    const digits = phone.replace(/\D/g, '');
    if (!digits) {
        return 'unknown';
    }
    if (digits.length <= 2) {
        return '*'.repeat(digits.length);
    }
    return '*'.repeat(digits.length - 2) + digits.slice(-2);
}

function isSessionError(error) {
    const message = String((error && error.message) || '').toLowerCase();
    return message.includes('auth') || message.includes('session');
}

// Awaited reply that never throws: msg.reply() returns a promise, and
// leaving it floating means a failed send (e.g. client disconnected)
// becomes an unhandled rejection, which terminates the Node process.
async function safeReply(msg, text) {
    try {
        await msg.reply(text);
    } catch (error) {
        console.error('Failed to send WhatsApp reply:', error && error.message ? error.message : error);
    }
}

module.exports = { normalizeReceiptItems, parseReceiptPayload, buildIdempotencyKey, isSessionError, safeReply, maskPhone };
