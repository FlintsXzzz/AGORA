// Unit tests for the gateway receipt payload helpers.
// Run with: node --test tests/  (no dependencies needed)

const { test } = require('node:test');
const assert = require('node:assert/strict');

const { normalizeReceiptItems, parseReceiptPayload, buildIdempotencyKey, isSessionError, safeReply, maskPhone } = require('../receiptPayload');

test('normalizeReceiptItems maps array payloads with fallbacks', () => {
    const items = normalizeReceiptItems([
        { item: 'Kopi', quantity: 2, price: 15000 },
        { name: 'Gula', qty: '3', amount: '8000' },
        { price: 500 },
    ]);
    assert.deepEqual(items, [
        { item: 'Kopi', quantity: 2, price: 15000 },
        { item: 'Gula', quantity: 3, price: 8000 },
        { item: 'item_3', quantity: 1, price: 500 },
    ]);
});

test('normalizeReceiptItems maps object payloads with items', () => {
    const items = normalizeReceiptItems({ items: [{ item: 'Teh', quantity: 1, price: 5000 }] });
    assert.deepEqual(items, [{ item: 'Teh', quantity: 1, price: 5000 }]);
});

test('normalizeReceiptItems returns [] for unrecognized payloads', () => {
    assert.deepEqual(normalizeReceiptItems(null), []);
    assert.deepEqual(normalizeReceiptItems('text'), []);
    assert.deepEqual(normalizeReceiptItems({}), []);
});

test('parseReceiptPayload parses fenced JSON string payloads', () => {
    const raw = '```json\n{"items":[{"item":"Kopi","quantity":2,"price":15000}],"total_amount":30000}\n```';
    const parsed = parseReceiptPayload(raw);
    assert.equal(parsed.items.length, 1);
    assert.equal(parsed.total_amount, 30000);
});

test('parseReceiptPayload computes total from items when total missing', () => {
    const parsed = parseReceiptPayload({
        items: [
            { item: 'Kopi', quantity: 2, price: 15000 },
            { item: 'Gula', quantity: 1, price: 8000 },
        ],
    });
    assert.equal(parsed.total_amount, 38000);
});

test('parseReceiptPayload accepts camelCase totalAmount', () => {
    const parsed = parseReceiptPayload({ items: [], totalAmount: 12345 });
    assert.equal(parsed.total_amount, 12345);
});

test('parseReceiptPayload returns empty result for invalid input', () => {
    assert.deepEqual(parseReceiptPayload(null), { items: [], total_amount: 0 });
    assert.deepEqual(parseReceiptPayload('not json at all'), { items: [], total_amount: 0 });
    assert.deepEqual(parseReceiptPayload(42), { items: [], total_amount: 0 });
});

test('buildIdempotencyKey is stable for the same message and number', () => {
    const first = buildIdempotencyKey('false_628123@c.us_ABCD', '628123');
    const second = buildIdempotencyKey('false_628123@c.us_ABCD', '628123');
    assert.equal(first, second);
    assert.match(first, /^wa-/);
});

test('buildIdempotencyKey returns null when the message id is missing', () => {
    assert.equal(buildIdempotencyKey(null, '628123'), null);
    assert.equal(buildIdempotencyKey(undefined, '628123'), null);
    assert.equal(buildIdempotencyKey('', '628123'), null);
});

test('buildIdempotencyKey differs for distinct messages', () => {
    const one = buildIdempotencyKey('false_628123@c.us_AAAA', '628123');
    const two = buildIdempotencyKey('false_628123@c.us_BBBB', '628123');
    assert.notEqual(one, two);
});

test('maskPhone keeps only the last two digits', () => {
    assert.equal(maskPhone('628123456789'), '**********89');
    assert.equal(maskPhone('0812-3456-78'), '********78');
    assert.equal(maskPhone('+62 812 3456 7890'), '***********90');
});

test('maskPhone handles short and non-string inputs safely', () => {
    assert.equal(maskPhone('12'), '**');
    assert.equal(maskPhone('1'), '*');
    assert.equal(maskPhone(''), 'unknown');
    assert.equal(maskPhone('no-digits'), 'unknown');
    assert.equal(maskPhone(null), 'unknown');
    assert.equal(maskPhone(undefined), 'unknown');
    assert.equal(maskPhone(628123), 'unknown');
    assert.equal(maskPhone({}), 'unknown');
});

test('isSessionError matches whatsapp session/auth failures', () => {
    assert.equal(isSessionError(new Error('Session closed')), true);
    assert.equal(isSessionError(new Error('auth_failure: browser closed')), true);
    assert.equal(isSessionError(new Error('Authentication failed')), true);
});

test('isSessionError rejects unrelated errors', () => {
    assert.equal(isSessionError(new Error('connect ECONNREFUSED 127.0.0.1:8000')), false);
    assert.equal(isSessionError(new Error('Request failed with status code 500')), false);
    assert.equal(isSessionError(null), false);
    assert.equal(isSessionError(undefined), false);
    assert.equal(isSessionError({}), false);
});

test('safeReply forwards text to msg.reply', async () => {
    const sent = [];
    const msg = { reply: async (text) => { sent.push(text); } };
    await safeReply(msg, 'hello');
    assert.deepEqual(sent, ['hello']);
});

test('safeReply swallows async reply failures', async () => {
    const msg = { reply: async () => { throw new Error('client disconnected'); } };
    await safeReply(msg, 'hello'); // must resolve, not reject
});

test('safeReply swallows synchronous reply throws', async () => {
    const msg = { reply: () => { throw new Error('no session'); } };
    await safeReply(msg, 'hello'); // must resolve, not throw
});
